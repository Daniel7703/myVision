"""Tests for the brand event clip pull and its export lifecycle."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from peewee import SqliteDatabase
from peewee_migrate import Router
from playhouse.sqliteq import SqliteQueueDatabase

from myVision.api.media_auth import deny_response_for_media_uri
from myVision.brand_camera.clips import fetch_event_clip
from myVision.brand_camera.errors import BrandCameraError, BrandCameraFailure
from myVision.brand_camera.providers.base import BrandEventClip
from myVision.brand_camera.state import BrandCameraBinding, BrandCameraStateStore
from myVision.config import FrigateConfig
from myVision.models import Event, Export, Recordings, ReviewSegment
from myVision.test.const import TEST_DB, TEST_DB_CLEANUPS, TEST_DB_PRAGMAS
from myVision.util.media import reset_exports, sync_exports

USERNAME = "brand-operator"
PASSWORD = "s3cr3t-pass"
HOST = "10.0.0.9"

CONFIG = {
    "mqtt": {"host": "mqtt"},
    "auth": {"roles": {"limited_user": ["front_door"], "desk_user": ["desk"]}},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        },
        "desk": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://127.0.0.1:8554/desk", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        },
    },
    "brand_cameras": {
        "accounts": {
            "home": {
                "provider": "reolink",
                "host": HOST,
                "username": USERNAME,
                "password": PASSWORD,
            }
        }
    },
}


class _ClipAdapter:
    """Adapter that answers from the test instead of from a device."""

    provider_id = "reolink"

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.metadata_error: BrandCameraError | None = None
        self.download_error: Exception | None = None

    def event_clip(self, account, device_id: str, clip_id: str) -> BrandEventClip:
        self.calls.append(("event_clip", clip_id))

        if self.metadata_error is not None:
            raise self.metadata_error

        return BrandEventClip(
            clip_id=clip_id,
            name="Porch motion",
            started_at=1700000000.0,
            duration=12.0,
        )

    def download_event_clip(
        self, account, device_id: str, clip_id: str, destination: str
    ) -> None:
        self.calls.append(("download_event_clip", clip_id))
        # the provider writes what it has before the transfer breaks
        with open(destination, "wb") as handle:
            handle.write(b"clip-bytes")

        if self.download_error is not None:
            raise self.download_error


class TestBrandEventClip(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.export_dir = os.path.join(self.directory.name, "exports")
        self.clips_dir = os.path.join(self.directory.name, "clips")
        os.makedirs(self.export_dir)
        os.makedirs(os.path.join(self.clips_dir, "export"))

        migrate_db = SqliteDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        Router(migrate_db).run()
        migrate_db.close()
        self.db = SqliteQueueDatabase(TEST_DB, pragmas=TEST_DB_PRAGMAS)
        self.db.bind([Event, Recordings, ReviewSegment, Export])

        self.config = FrigateConfig(**CONFIG)
        self.request = SimpleNamespace(
            app=SimpleNamespace(frigate_config=self.config, dispatcher=None)
        )
        self.state = BrandCameraStateStore(
            os.path.join(self.directory.name, "state.json")
        )
        self.state.put(
            BrandCameraBinding(
                camera="desk",
                provider="reolink",
                account="home",
                device_id="0",
                device_name="home 0",
                stream_name="desk",
                created_at=1.0,
                updated_at=1.0,
            )
        )
        self.adapter = _ClipAdapter()

        patches = [
            patch("myVision.record.export.EXPORT_DIR", self.export_dir),
            patch("myVision.brand_camera.clips.CLIPS_DIR", self.clips_dir),
            patch("myVision.util.media.EXPORT_DIR", self.export_dir),
            patch("myVision.util.media.CLIPS_DIR", self.clips_dir),
            patch("myVision.api.media_auth.EXPORT_DIR", self.export_dir),
            patch("myVision.api.media_auth.CLIPS_DIR", self.clips_dir),
            patch("myVision.brand_camera.clips.get_adapter", return_value=self.adapter),
            # the first provider declares no event clips, so the guard is
            # replaced by a provider that declares them for the pull tests
            patch("myVision.brand_camera.clips.ensure_capability"),
            patch("myVision.brand_camera.clips.subprocess.run", side_effect=self._run),
        ]

        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self):
        if not self.db.is_closed():
            self.db.close()

        for path in TEST_DB_CLEANUPS:
            try:
                os.remove(path)
            except OSError:
                pass

    @staticmethod
    def _run(args, **kwargs):
        with open(args[-1], "wb") as handle:
            handle.write(b"thumb-bytes")

        return SimpleNamespace(returncode=0)

    # helpers

    def _pull(self, clip_id: str = "clip-1", name: str | None = None) -> dict:
        return fetch_event_clip(self.request, self.state, "desk", clip_id, name)

    def _exports(self) -> list[Export]:
        return list(Export.select().order_by(Export.id))

    def _export_files(self) -> list[str]:
        return sorted(os.listdir(self.export_dir))

    def _thumb_files(self) -> list[str]:
        return sorted(os.listdir(os.path.join(self.clips_dir, "export")))

    def _media_files(self) -> list[str]:
        return self._export_files() + self._thumb_files()

    # registration

    def test_a_pulled_clip_is_registered_as_an_export(self):
        export = self._pull()

        self.assertEqual(
            self.adapter.calls,
            [("event_clip", "clip-1"), ("download_event_clip", "clip-1")],
        )
        self.assertEqual(self._export_files(), [os.path.basename(export["video_path"])])
        self.assertEqual(self._thumb_files(), [f"{export['id']}.webp"])
        self.assertEqual(export["camera"], "desk")
        self.assertEqual(export["name"], "Porch motion")
        self.assertEqual(export["date"], 1700000000.0)
        self.assertTrue(export["video_path"].startswith(self.export_dir + os.sep))
        self.assertTrue(
            export["thumb_path"].startswith(
                os.path.join(self.clips_dir, "export") + os.sep
            )
        )
        self.assertFalse(
            any(name.endswith(".part") for name in self._export_files()),
            self._export_files(),
        )

        rows = self._exports()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].id, export["id"])
        self.assertEqual(rows[0].camera, "desk")
        self.assertEqual(rows[0].name, "Porch motion")
        self.assertEqual(rows[0].video_path, export["video_path"])
        self.assertEqual(rows[0].thumb_path, export["thumb_path"])
        self.assertFalse(rows[0].in_progress)
        self.assertIsNone(self.state.get("desk").last_error)

    def test_a_renamed_clip_keeps_the_provider_name_out_of_the_path(self):
        export = self._pull(name="Front porch 12:00")

        self.assertEqual(export["name"], "Front porch 12:00")
        self.assertTrue(os.path.isfile(export["video_path"]))
        self.assertEqual(os.path.dirname(export["video_path"]), self.export_dir)

    def test_a_registered_clip_is_kept_by_media_sync(self):
        export = self._pull()

        result = sync_exports()

        self.assertIsNone(result.error)
        self.assertEqual(result.orphans_found, 0)
        self.assertEqual(result.orphans_deleted, 0)
        self.assertTrue(os.path.isfile(export["video_path"]))
        self.assertTrue(os.path.isfile(export["thumb_path"]))
        self.assertEqual([row.id for row in self._exports()], [export["id"]])

    def test_media_reset_removes_the_clip_and_its_record(self):
        export = self._pull()

        result = reset_exports()

        self.assertIsNone(result.error)
        self.assertFalse(os.path.exists(export["video_path"]))
        self.assertEqual(self._exports(), [])

        # the export reset only collects legacy .jpg thumbnails, so the
        # remaining .webp thumbnail is reclaimed by the next media sync
        self.assertEqual(self._thumb_files(), [f"{export['id']}.webp"])
        reclaimed = sync_exports(force=True)
        self.assertIsNone(reclaimed.error)
        self.assertEqual(self._thumb_files(), [])

    def test_a_clip_is_stored_only_in_the_export_directories(self):
        self._pull()

        stored: list[str] = []

        for root, _dirs, files in os.walk(self.directory.name):
            for name in files:
                stored.append(
                    os.path.relpath(os.path.join(root, name), self.directory.name)
                )

        self.assertEqual(
            sorted(stored),
            sorted(
                [
                    "state.json",
                    os.path.join("exports", self._export_files()[0]),
                    os.path.join("clips", "export", self._thumb_files()[0]),
                ]
            ),
        )

    # failures

    def test_a_provider_error_leaves_no_file_and_no_record(self):
        self.adapter.download_error = BrandCameraError(
            BrandCameraFailure.interface_unavailable,
            "The Reolink device answered HTTP 500 for the clip download",
        )

        with self.assertRaises(BrandCameraError) as raised:
            self._pull()

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.interface_unavailable
        )
        self.assertEqual(self._media_files(), [])
        self.assertEqual(self._exports(), [])
        self.assertEqual(
            self.state.get("desk").last_error_code, "interface_unavailable"
        )

    def test_an_interrupted_download_leaves_no_partial_file(self):
        self.adapter.download_error = OSError("connection reset by peer")

        with self.assertRaises(BrandCameraError) as raised:
            self._pull()

        self.assertEqual(raised.exception.failure, BrandCameraFailure.internal)
        self.assertEqual(self._media_files(), [])
        self.assertEqual(self._exports(), [])

    def test_a_registration_failure_removes_the_stored_files(self):
        with patch.object(Export, "insert", side_effect=Exception("database is down")):
            with self.assertRaises(BrandCameraError) as raised:
                self._pull()

        self.assertEqual(raised.exception.failure, BrandCameraFailure.internal)
        self.assertEqual(self._media_files(), [])
        self.assertEqual(self._exports(), [])

    def test_an_unknown_camera_is_refused(self):
        with self.assertRaises(BrandCameraError) as raised:
            fetch_event_clip(self.request, self.state, "front_door", "clip-1")

        self.assertEqual(raised.exception.failure, BrandCameraFailure.unknown_camera)
        self.assertEqual(self.adapter.calls, [])
        self.assertEqual(self._media_files(), [])

    # capability and interface refusals

    def test_a_provider_without_the_capability_is_refused(self):
        # the real guard runs again: the first provider declares no event clips
        with patch(
            "myVision.brand_camera.clips.ensure_capability",
            side_effect=BrandCameraError(
                BrandCameraFailure.capability_unsupported,
                "Reolink does not support event clips: no documented clip interface",
            ),
        ):
            with self.assertRaises(BrandCameraError) as raised:
                self._pull()

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.capability_unsupported
        )
        self.assertIn("event clips", raised.exception.message)
        self.assertEqual(self.adapter.calls, [])
        self.assertEqual(self._media_files(), [])
        self.assertEqual(self._exports(), [])

    def test_an_unavailable_interface_is_refused(self):
        self.adapter.metadata_error = BrandCameraError(
            BrandCameraFailure.interface_unavailable,
            "The Reolink device does not expose a clip interface",
        )

        with self.assertRaises(BrandCameraError) as raised:
            self._pull()

        self.assertEqual(
            raised.exception.failure, BrandCameraFailure.interface_unavailable
        )
        self.assertEqual(self.adapter.calls, [("event_clip", "clip-1")])
        self.assertEqual(self._media_files(), [])
        self.assertEqual(self._exports(), [])
        self.assertEqual(
            self.state.get("desk").last_error_code, "interface_unavailable"
        )

    # authorization

    def test_media_authorization_follows_the_camera(self):
        export = self._pull()
        video_uri = f"/exports/{os.path.basename(export['video_path'])}"
        thumb_uri = f"/clips/export/{export['id']}.webp"

        for uri in (video_uri, thumb_uri):
            with self.subTest(uri=uri):
                self.assertIsNone(
                    deny_response_for_media_uri(uri, "admin", self.config)
                )
                self.assertIsNone(
                    deny_response_for_media_uri(uri, "desk_user", self.config)
                )
                self.assertEqual(
                    deny_response_for_media_uri(uri, "limited_user", self.config), 403
                )

    def test_an_unregistered_clip_is_denied_for_a_restricted_role(self):
        self.assertEqual(
            deny_response_for_media_uri(
                "/exports/desk_missing.mp4", "limited_user", self.config
            ),
            403,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
