"""Tests for chat attachment storage, migration and lifecycle cleanup."""

import importlib.util
import os
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase
from peewee_migrate.migrator import Migrator

from myVision.chat_attachments.lifecycle import (
    PENDING_TTL_HOURS,
    ChatAttachmentMaintenance,
    attachment_in_flight,
    cleanup_on_startup,
    delete_conversation_attachment_records,
    delete_conversation_attachments,
    pending_expires_at,
    purge_expired_pending,
    purge_orphan_files,
)
from myVision.chat_attachments.registry import (
    AttachmentBindingError,
    bind_attachments_to_message,
    build_user_message_content,
    validate_attachment_ids,
)
from myVision.chat_attachments.store import (
    AttachmentStorageError,
    attachment_dir,
    attachment_path,
    delete_attachment_dir,
    delete_attachment_file,
    read_attachment_file,
    write_attachment_file,
)
from myVision.models import ChatAttachment
from myVision.test.test_chat_conversations import MIGRATIONS_DIR, ChatDatabaseTestCase

MIGRATION_NAME = "045_create_chat_attachments"
ATTACHMENT_TABLE = "chatattachment"


def _load_migration() -> ModuleType:
    path = MIGRATIONS_DIR / f"{MIGRATION_NAME}.py"
    spec = importlib.util.spec_from_file_location(MIGRATION_NAME, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestChatAttachmentMigration(ChatDatabaseTestCase):
    def test_migration_creates_attachment_table(self) -> None:
        applied = self.migrate()

        self.assertIn(MIGRATION_NAME, applied)
        self.assertIn(ATTACHMENT_TABLE, self.tables())

    def test_migration_sql_is_idempotent(self) -> None:
        self.migrate()
        module = _load_migration()

        for _ in range(2):
            migrator = Migrator(self.db)
            module.migrate(migrator, self.db)
            migrator()

        self.assertIn(ATTACHMENT_TABLE, self.tables())

    def test_rollback_drops_attachment_table(self) -> None:
        self.migrate()
        module = _load_migration()
        migrator = Migrator(self.db)

        module.rollback(migrator, self.db)
        migrator()

        self.assertNotIn(ATTACHMENT_TABLE, self.tables())


class AttachmentDatabaseTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.db = SqliteDatabase(self.tmp.name)
        ChatAttachment.bind(self.db, bind_refs=False, bind_backrefs=False)
        self.db.connect()
        self.db.create_tables([ChatAttachment])

        self.root_tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.root_tmp.name)
        self.root_patch = patch(
            "myVision.chat_attachments.store.ATTACHMENT_ROOT", self.root
        )
        self.root_patch.start()

    def tearDown(self) -> None:
        self.root_patch.stop()
        self.root_tmp.cleanup()
        self.db.close()
        os.unlink(self.tmp.name)

    def make_attachment(self, attachment_id: str = "att-1", **overrides):
        now = datetime.now(UTC).replace(tzinfo=None)
        values = dict(
            id=attachment_id,
            user="owner",
            conversation_id=None,
            message_id=None,
            kind="image",
            name="photo.png",
            media_type="image/png",
            storage_path=str(self.root / attachment_id / "source.png"),
            size_bytes=0,
            status="pending",
            preview={"width": 100, "height": 80},
            created_at=now,
            expires_at=now + timedelta(hours=PENDING_TTL_HOURS),
        )
        values.update(overrides)
        return ChatAttachment.create(**values)


class TestAttachmentStore(AttachmentDatabaseTestCase):
    def test_write_and_read_roundtrip(self) -> None:
        path, size = write_attachment_file("att-1", "source.png", b"png-data")

        self.assertEqual(size, 8)
        self.assertEqual(Path(path).read_bytes(), b"png-data")
        self.assertEqual(oct(Path(path).stat().st_mode & 0o777), "0o644")
        self.assertEqual(read_attachment_file(path), b"png-data")

    def test_replaces_existing_file_atomically(self) -> None:
        path, _ = write_attachment_file("att-1", "source.png", b"old")
        write_attachment_file("att-1", "source.png", b"new")

        self.assertEqual(Path(path).read_bytes(), b"new")

    def test_failed_replace_leaves_no_file(self) -> None:
        with patch(
            "myVision.chat_attachments.store.os.replace", side_effect=OSError("boom")
        ):
            with self.assertRaises(AttachmentStorageError):
                write_attachment_file("att-1", "source.png", b"data")

        target = attachment_path("att-1", "source.png")
        self.assertFalse(target.exists())
        self.assertEqual(list(target.parent.iterdir()), [])

    def test_rejects_traversal_identifiers_and_filenames(self) -> None:
        for attachment_id in ("", ".", "..", "a/b", "/etc", ".hidden"):
            with self.assertRaises(AttachmentStorageError):
                attachment_dir(attachment_id)
        for filename in ("", "..", "../escape", "a/b", ".hidden"):
            with self.assertRaises(AttachmentStorageError):
                attachment_path("att-1", filename)

    def test_rejects_paths_outside_root(self) -> None:
        for path in ("/etc/passwd", "relative/path"):
            with self.assertRaises(AttachmentStorageError):
                read_attachment_file(path)
            with self.assertRaises(AttachmentStorageError):
                delete_attachment_file(path)

    def test_delete_dir_removes_nested_files_and_is_idempotent(self) -> None:
        source, _ = write_attachment_file("att-1", "source.png", b"image")
        write_attachment_file("att-1", "thumb.jpg", b"thumb")
        nested, _ = write_attachment_file("att-1", "frame-1.jpg", b"frame")

        self.assertTrue(delete_attachment_dir("att-1"))
        self.assertFalse(Path(source).exists())
        self.assertFalse(Path(nested).exists())
        self.assertFalse(attachment_dir("att-1").exists())
        self.assertTrue(delete_attachment_dir("att-1"))


class TestAttachmentLifecycle(AttachmentDatabaseTestCase):
    def test_pending_expiry_is_24_hours(self) -> None:
        now = datetime(2026, 1, 1, 12, 0, 0)
        self.assertEqual(
            pending_expires_at(now),
            now + timedelta(hours=PENDING_TTL_HOURS),
        )

    def test_purge_expired_pending_removes_rows_and_files(self) -> None:
        expired = self.make_attachment(
            "expired",
            expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1),
        )
        write_attachment_file(expired.id, "source.png", b"old")
        bound = self.make_attachment(
            "bound",
            status="bound",
            conversation_id="conv-1",
            expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1),
        )
        write_attachment_file(bound.id, "source.png", b"keep")

        removed = purge_expired_pending()

        self.assertEqual(removed, 1)
        self.assertIsNone(ChatAttachment.get_or_none(ChatAttachment.id == "expired"))
        self.assertFalse(attachment_dir("expired").exists())
        self.assertIsNotNone(ChatAttachment.get_or_none(ChatAttachment.id == "bound"))
        self.assertTrue(attachment_dir("bound").exists())

    def test_purge_orphan_files_removes_stale_unreferenced_directories(self) -> None:
        referenced = self.make_attachment("referenced")
        write_attachment_file(referenced.id, "source.png", b"keep")
        orphan = self.make_attachment(
            "orphan", status="failed", conversation_id="conv-1"
        )
        write_attachment_file(orphan.id, "source.png", b"drop")
        ChatAttachment.delete().where(ChatAttachment.id == "orphan").execute()
        old = time.time() - 48 * 60 * 60
        os.utime(attachment_dir("orphan"), (old, old))

        removed = purge_orphan_files()

        self.assertEqual(removed, 1)
        self.assertFalse(attachment_dir("orphan").exists())
        self.assertTrue(attachment_dir("referenced").exists())

    def test_cleanup_on_startup_runs_both_purges(self) -> None:
        self.make_attachment(
            "expired",
            expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1),
        )
        write_attachment_file("expired", "source.png", b"old")
        write_attachment_file("orphan", "source.png", b"drop")
        old = time.time() - 48 * 60 * 60
        os.utime(attachment_dir("orphan"), (old, old))

        expired, orphans = cleanup_on_startup()

        self.assertEqual(expired, 1)
        self.assertEqual(orphans, 1)
        self.assertIsNone(ChatAttachment.get_or_none(ChatAttachment.id == "expired"))

    def test_delete_conversation_attachments_removes_rows_and_files(self) -> None:
        first = self.make_attachment(
            "att-1",
            status="bound",
            conversation_id="conv-1",
            expires_at=None,
        )
        second = self.make_attachment(
            "att-2",
            status="bound",
            conversation_id="conv-1",
            expires_at=None,
        )
        other = self.make_attachment(
            "att-3",
            status="bound",
            conversation_id="conv-2",
            expires_at=None,
        )
        for item in (first, second, other):
            write_attachment_file(item.id, "source.png", b"data")

        ids = delete_conversation_attachment_records("conv-1")
        self.assertEqual(sorted(ids), ["att-1", "att-2"])
        self.assertEqual(
            ChatAttachment.select()
            .where(ChatAttachment.conversation_id == "conv-1")
            .count(),
            0,
        )
        self.assertEqual(delete_conversation_attachments("conv-1"), 0)

        self.make_attachment(
            "att-4", status="bound", conversation_id="conv-1", expires_at=None
        )
        write_attachment_file("att-4", "source.png", b"data")
        self.assertEqual(delete_conversation_attachments("conv-1"), 1)
        self.assertFalse(attachment_dir("att-4").exists())
        self.assertTrue(attachment_dir(other.id).exists())


class TestAttachmentMaintenance(AttachmentDatabaseTestCase):
    def _expired_attachment(self, attachment_id: str):
        attachment = self.make_attachment(
            attachment_id,
            expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1),
        )
        write_attachment_file(attachment.id, "source.png", b"old")
        return attachment

    def test_run_once_cleans_expired_and_orphans_and_logs_stats(self) -> None:
        self._expired_attachment("expired")
        write_attachment_file("orphan", "source.png", b"drop")
        old = time.time() - 48 * 60 * 60
        os.utime(attachment_dir("orphan"), (old, old))
        maintenance = ChatAttachmentMaintenance(
            3600, root=self.root, stop_event=threading.Event()
        )

        with self.assertLogs(
            "myVision.chat_attachments.lifecycle", level="INFO"
        ) as logs:
            result = maintenance.run_once()

        self.assertEqual(result, (1, 1))
        self.assertFalse(attachment_dir("expired").exists())
        self.assertFalse(attachment_dir("orphan").exists())
        joined = "\n".join(logs.output)
        self.assertIn("cleaned 1 expired pending attachments and 1 orphan", joined)

    def test_maintenance_thread_starts_and_stops_gracefully(self) -> None:
        self._expired_attachment("expired-thread")
        stop = threading.Event()
        maintenance = ChatAttachmentMaintenance(0.01, root=self.root, stop_event=stop)
        maintenance.start()
        try:
            deadline = time.monotonic() + 3
            while (
                time.monotonic() < deadline
                and attachment_dir("expired-thread").exists()
            ):
                time.sleep(0.02)
            self.assertFalse(attachment_dir("expired-thread").exists())
        finally:
            stop.set()
            maintenance.stop(timeout=2)
        self.assertFalse(maintenance.is_alive)

    def test_maintenance_run_once_isolates_unexpected_failures(self) -> None:
        maintenance = ChatAttachmentMaintenance(
            3600, root=self.root, stop_event=threading.Event()
        )
        with (
            patch(
                "myVision.chat_attachments.lifecycle.purge_expired_pending",
                side_effect=RuntimeError("db locked"),
            ),
            self.assertLogs("myVision.chat_attachments.lifecycle", level="ERROR"),
        ):
            self.assertEqual(maintenance.run_once(), (0, 0))

    def test_expired_pending_deletes_other_entries_when_one_directory_fails(
        self,
    ) -> None:
        self._expired_attachment("broken")
        self._expired_attachment("healthy")
        calls = 0

        def delete_dir(attachment_id: str, root=None) -> bool:
            nonlocal calls
            calls += 1
            if attachment_id == "broken":
                raise OSError("permission denied")
            return delete_attachment_dir(attachment_id)

        with (
            patch(
                "myVision.chat_attachments.lifecycle.delete_attachment_dir",
                side_effect=delete_dir,
            ),
            self.assertLogs("myVision.chat_attachments.lifecycle", level="ERROR"),
        ):
            removed = purge_expired_pending()

        self.assertEqual(removed, 2)
        self.assertEqual(calls, 2)
        self.assertIsNone(ChatAttachment.get_or_none(ChatAttachment.id == "broken"))
        self.assertIsNone(ChatAttachment.get_or_none(ChatAttachment.id == "healthy"))
        self.assertFalse(attachment_dir("healthy").exists())

    def test_in_flight_attachment_is_protected_from_purges(self) -> None:
        self._expired_attachment("uploading")
        write_attachment_file("uploading-dir", "source.png", b"new")
        old = time.time() - 48 * 60 * 60
        os.utime(attachment_dir("uploading-dir"), (old, old))

        with attachment_in_flight("uploading", "uploading-dir"):
            self.assertEqual(purge_expired_pending(), 0)
            self.assertEqual(purge_orphan_files(), 0)
            self.assertTrue(attachment_dir("uploading").exists())
            self.assertTrue(attachment_dir("uploading-dir").exists())

        self.assertEqual(purge_expired_pending(), 1)
        self.assertEqual(purge_orphan_files(), 1)
        self.assertFalse(attachment_dir("uploading").exists())
        self.assertFalse(attachment_dir("uploading-dir").exists())


class TestAppDatabaseBinding(unittest.TestCase):
    def _app(self, *, cleanup_enabled: bool = True, interval: int = 15):
        from myVision.app import FrigateApp

        app = object.__new__(FrigateApp)
        app.config_holder = SimpleNamespace(
            config=SimpleNamespace(
                database=SimpleNamespace(path="/tmp/unused-myVision.db"),
                cameras={},
                chat=SimpleNamespace(
                    artifacts=SimpleNamespace(enabled=False),
                    attachments=SimpleNamespace(
                        cleanup_enabled=cleanup_enabled,
                        cleanup_interval_minutes=interval,
                    ),
                ),
            )
        )
        app.stop_event = MagicMock()
        return app

    def test_bind_database_includes_chat_attachment(self) -> None:
        from myVision.app import FrigateApp

        app = self._app()
        fake_db = MagicMock()

        with patch("myVision.app.SqliteVecQueueDatabase", return_value=fake_db):
            FrigateApp.bind_database(app)

        models = fake_db.bind.call_args.args[0]
        self.assertIn(ChatAttachment, models)
        self.assertIs(app.db, fake_db)

    def test_startup_cleanup_runs_attachment_lifecycle(self) -> None:
        from myVision.app import FrigateApp

        app = self._app()
        with patch("myVision.chat_attachments.lifecycle.cleanup_on_startup") as cleanup:
            FrigateApp.cleanup_chat_attachments(app)

        cleanup.assert_called_once_with()

    def test_startup_cleanup_logs_and_continues_on_failure(self) -> None:
        from myVision.app import FrigateApp

        app = self._app()
        with (
            patch(
                "myVision.chat_attachments.lifecycle.cleanup_on_startup",
                side_effect=OSError("disk unavailable"),
            ),
            self.assertLogs("myVision.app", level="ERROR") as logs,
        ):
            FrigateApp.cleanup_chat_attachments(app)

        self.assertIn(
            "Failed to clean up chat attachments on startup", "\n".join(logs.output)
        )

    def test_maintenance_starts_with_configured_interval(self) -> None:
        from myVision.app import FrigateApp

        app = self._app(interval=12)
        maintenance = MagicMock()
        with patch(
            "myVision.chat_attachments.lifecycle.ChatAttachmentMaintenance",
            return_value=maintenance,
        ) as factory:
            FrigateApp.start_chat_attachment_maintenance(app)

        factory.assert_called_once_with(12 * 60, stop_event=app.stop_event)
        maintenance.start.assert_called_once_with()
        self.assertIs(app.chat_attachment_maintenance, maintenance)

    def test_maintenance_disabled_by_config_does_not_start(self) -> None:
        from myVision.app import FrigateApp

        app = self._app(cleanup_enabled=False)
        with patch(
            "myVision.chat_attachments.lifecycle.ChatAttachmentMaintenance"
        ) as factory:
            FrigateApp.start_chat_attachment_maintenance(app)

        factory.assert_not_called()
        self.assertIsNone(app.chat_attachment_maintenance)

    def test_maintenance_start_failure_keeps_app_alive(self) -> None:
        from myVision.app import FrigateApp

        app = self._app()
        with (
            patch(
                "myVision.chat_attachments.lifecycle.ChatAttachmentMaintenance",
                side_effect=RuntimeError("thread already started"),
            ),
            self.assertLogs("myVision.app", level="ERROR") as logs,
        ):
            FrigateApp.start_chat_attachment_maintenance(app)

        self.assertIsNone(app.chat_attachment_maintenance)
        self.assertIn(
            "Failed to start chat attachment maintenance", "\n".join(logs.output)
        )


class TestAttachmentRegistry(AttachmentDatabaseTestCase):
    """Tests for attachment validation, bind and message content helpers."""

    def _attachment(self, attachment_id: str, **overrides):
        attachment = self.make_attachment(attachment_id, **overrides)
        write_attachment_file(attachment.id, "source.png", b"data")
        return attachment

    def test_build_user_message_content_plain_and_structured(self) -> None:
        self.assertEqual(build_user_message_content("hello", []), "hello")
        self.assertEqual(
            build_user_message_content("hello", [self.make_attachment("att-1")]),
            [
                {"type": "text", "text": "hello"},
                {
                    "type": "attachment",
                    "attachment_id": "att-1",
                    "kind": "image",
                    "name": "photo.png",
                    "media_type": "image/png",
                    "size_bytes": 0,
                },
            ],
        )

        attachments = [
            self.make_attachment("second"),
            self.make_attachment("first"),
        ]
        content = build_user_message_content(None, attachments)
        self.assertEqual(
            [part.get("attachment_id") for part in content],
            ["second", "first"],
        )
        self.assertNotIn("storage_path", content[0])

        parts = [{"type": "text", "text": "keep"}]
        self.assertEqual(
            build_user_message_content(parts, [self.make_attachment("att-list")])[:2],
            [parts[0], content[0] | {"attachment_id": "att-list"}],
        )

    def test_validate_attachment_ids_preserves_order(self) -> None:
        self._attachment("att-1")
        self._attachment("att-2")
        rows = validate_attachment_ids("owner", ["att-2", "att-1"])
        self.assertEqual([row.id for row in rows], ["att-2", "att-1"])

    def test_validate_attachment_ids_rejects_limits_and_invalid(self) -> None:
        attachments = [self.make_attachment(f"att-{i}") for i in range(9)]
        with self.assertRaises(AttachmentBindingError) as ctx:
            validate_attachment_ids("owner", [item.id for item in attachments])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("at most 8", str(ctx.exception))

        self._attachment("att-dup")
        with self.assertRaises(AttachmentBindingError) as ctx:
            validate_attachment_ids("owner", ["att-dup", "att-dup"])
        self.assertEqual(ctx.exception.status_code, 400)

        with self.assertRaises(AttachmentBindingError) as ctx:
            validate_attachment_ids("owner", ["missing"])
        self.assertEqual(ctx.exception.status_code, 404)

        self.make_attachment("other-user", user="other")
        with self.assertRaises(AttachmentBindingError) as ctx:
            validate_attachment_ids("owner", ["other-user"])
        self.assertEqual(ctx.exception.status_code, 404)

        self.make_attachment("bound", status="bound")
        with self.assertRaises(AttachmentBindingError) as ctx:
            validate_attachment_ids("owner", ["bound"])
        self.assertEqual(ctx.exception.status_code, 400)

        expired = self.make_attachment(
            "expired",
            expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1),
        )
        with self.assertRaises(AttachmentBindingError) as ctx:
            validate_attachment_ids("owner", [expired.id])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIsNone(ChatAttachment.get_or_none(ChatAttachment.id == expired.id))

        self._attachment("bad-kind", kind="pdf")
        with self.assertRaises(AttachmentBindingError) as ctx:
            validate_attachment_ids("owner", ["bad-kind"])
        self.assertEqual(ctx.exception.status_code, 400)

        self.make_attachment("missing-file")
        with self.assertRaises(AttachmentBindingError) as ctx:
            validate_attachment_ids("owner", ["missing-file"])
        self.assertEqual(ctx.exception.status_code, 400)

    def test_bind_attachments_is_one_time_and_owned(self) -> None:
        self._attachment("att-1")
        self._attachment("att-2")
        self.make_attachment("att-3", user="other")

        bind_attachments_to_message("conv-1", "msg-1", [], "owner")

        bind_attachments_to_message("conv-1", "msg-1", ["att-1", "att-2"], "owner")
        for attachment_id in ("att-1", "att-2"):
            row = ChatAttachment.get(ChatAttachment.id == attachment_id)
            self.assertEqual(row.conversation_id, "conv-1")
            self.assertEqual(row.message_id, "msg-1")
            self.assertEqual(row.status, "bound")
            self.assertIsNone(row.expires_at)

        with self.assertRaises(AttachmentBindingError) as ctx:
            bind_attachments_to_message("conv-1", "msg-2", ["att-1"], "owner")
        self.assertEqual(ctx.exception.status_code, 409)

        with self.assertRaises(AttachmentBindingError) as ctx:
            bind_attachments_to_message("conv-1", "msg-3", ["att-3"], "owner")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(
            ChatAttachment.get(ChatAttachment.id == "att-3").status, "pending"
        )


if __name__ == "__main__":
    unittest.main()
