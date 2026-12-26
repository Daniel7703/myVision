"""Tests for center media index, playback authorization, and edge location queries."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from myVision.scale.local_media import LocalMediaServer, LocalSnapshotStore
from myVision.scale.media import (
    MediaLocation,
    MediaUnavailableError,
)
from myVision.scale.media_index import (
    CameraAccessPolicy,
    InvalidMediaIndexError,
    MediaIndexClosedError,
    SqliteMediaLocator,
)
from myVision.scale.recording import LocalSegmentIndex, RecordingWriter
from myVision.test.scale_contract_suite import MediaLocatorContractMixin
from myVision.test.test_scale_local_media import (
    _AllowListPolicy,
    _request,
)


def _location(
    media_id: str = "media-1",
    *,
    node_id: str | None = "node-1",
    camera_id: str = "cam-a",
    available: bool = True,
    unavailable_reason: str | None = None,
    expires_at: float | None = None,
    uri: str = "http://edge-a.local/media/1",
) -> MediaLocation:
    return MediaLocation(
        media_id=media_id,
        event_id="event-1",
        camera_id=camera_id,
        kind="recording",
        node_id=node_id,
        uri=uri,
        available=available,
        unavailable_reason=unavailable_reason,
        expires_at=expires_at,
    )


class SqliteMediaLocatorContractTest(MediaLocatorContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.media_locator = SqliteMediaLocator(":memory:")

    def tearDown(self) -> None:
        self.media_locator.close()


class TestSqliteMediaLocator(unittest.TestCase):
    def test_playback_decisions_cover_authorized_forbidden_unavailable_and_missing(
        self,
    ) -> None:
        locator = SqliteMediaLocator(":memory:")
        self.addCleanup(locator.close)
        locator.put(
            _location(
                "recording:seg-1",
                camera_id="front_door",
                uri="http://edge-a.local/media/recordings/seg-1",
            )
        )
        policy = CameraAccessPolicy(["front_door"])

        decision = locator.query_playback(
            "recording:seg-1",
            "viewer",
            policy,
            ttl_seconds=60,
            now=100.0,
        )
        self.assertTrue(decision.authorized)
        self.assertEqual(decision.status, "authorized")
        self.assertIsNone(decision.reason)
        self.assertIsNotNone(decision.grant)
        assert decision.grant is not None
        self.assertEqual(decision.grant.expires_at, 160.0)
        self.assertEqual(decision.grant.subject, "viewer")
        self.assertIn("subject=viewer", decision.grant.url)
        self.assertIn("expires=160", decision.grant.url)
        self.assertEqual(decision.to_dict()["url"], decision.grant.url)
        self.assertEqual(
            decision.to_dict()["location"]["media_id"],  # type: ignore[index]
            "recording:seg-1",
        )

        forbidden = locator.query_playback(
            "recording:seg-1", "viewer", CameraAccessPolicy([]), now=100.0
        )
        self.assertFalse(forbidden.authorized)
        self.assertEqual(forbidden.status, "forbidden")
        self.assertIsNone(forbidden.grant)
        self.assertIsNone(forbidden.to_dict()["url"])
        blank = locator.query_playback("recording:seg-1", "   ", policy, now=100.0)
        self.assertEqual(blank.status, "forbidden")

        missing = locator.query_playback("missing", "viewer", policy, now=100.0)
        self.assertEqual(missing.status, "not_found")
        self.assertIsNone(missing.to_dict()["location"])
        self.assertIsNone(missing.to_dict()["url"])

        locator.update_availability(
            "recording:seg-1", available=False, reason="deleted"
        )
        unavailable = locator.query_playback(
            "recording:seg-1", "viewer", policy, now=100.0
        )
        self.assertEqual(unavailable.status, "unavailable")
        self.assertEqual(unavailable.reason, "deleted")
        self.assertIsNone(unavailable.to_dict()["url"])
        locator.update_availability("recording:seg-1", available=True)

        locator.set_node_availability("node-1", available=False, reason="offline")
        node_down = locator.query_playback(
            "recording:seg-1", "viewer", policy, now=100.0
        )
        self.assertEqual(node_down.status, "unavailable")
        self.assertEqual(node_down.reason, "offline")
        self.assertIsNone(node_down.to_dict()["url"])
        locator.set_node_availability("node-1", available=True)

        locator.put(
            _location(
                "snapshot:snap-1",
                camera_id="front_door",
                expires_at=100.0,
            )
        )
        expired = locator.query_playback("snapshot:snap-1", "viewer", policy, now=100.0)
        self.assertEqual(expired.status, "unavailable")
        self.assertEqual(expired.reason, "expired")
        self.assertIsNone(expired.to_dict()["url"])
        before = locator.query_playback(
            "snapshot:snap-1", "viewer", policy, now=99.0, ttl_seconds=10
        )
        self.assertTrue(before.authorized)
        assert before.grant is not None
        self.assertEqual(before.grant.expires_at, 109.0)

    def test_listing_persistence_validation_and_closed_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "media-index.sqlite3"
            with SqliteMediaLocator(path) as locator:
                locator.put(_location("media-a", camera_id="front", node_id="edge-a"))
                locator.put(
                    _location(
                        "media-b",
                        camera_id="garage",
                        node_id="edge-b",
                        available=False,
                        unavailable_reason="deleted",
                    )
                )
                self.assertEqual(
                    [item.media_id for item in locator.list_locations()],
                    ["media-a", "media-b"],
                )
                self.assertEqual(
                    [
                        item.media_id
                        for item in locator.list_locations(node_id="edge-b")
                    ],
                    ["media-b"],
                )
                self.assertEqual(
                    [item.media_id for item in locator.list_locations(available=False)],
                    ["media-b"],
                )
                self.assertEqual(
                    [
                        item.media_id
                        for item in locator.list_locations(camera_id="none")
                    ],
                    [],
                )
            with SqliteMediaLocator(path) as reopened:
                self.assertEqual(reopened.get("media-a").camera_id, "front")  # type: ignore[union-attr]
                self.assertIsNone(reopened.get("missing"))
                with self.assertRaises(InvalidMediaIndexError):
                    reopened.put(_location(""))  # type: ignore[arg-type]
                with self.assertRaises(InvalidMediaIndexError):
                    reopened.put(
                        MediaLocation(
                            media_id="bad",
                            event_id="",
                            camera_id="front",
                            kind="recording",
                            node_id=None,
                            uri="http://example.test/media",
                            available="yes",  # type: ignore[arg-type]
                        )
                    )
                with self.assertRaises(InvalidMediaIndexError):
                    reopened.list_locations(kind="")
        with self.assertRaises(MediaIndexClosedError):
            reopened.get("media-a")


class TestLocalMediaLocationQuery(unittest.TestCase):
    def test_edge_location_query_authorizes_and_reports_unavailable_metadata(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recordings_root = root / "recordings"
            writer = RecordingWriter(
                "edge-a", epoch=1, root_dir=recordings_root, segment_seconds=60.0
            )
            segment = writer.append_chunk(
                "front", b"video-data", timestamp=1000.0, duration=1.0, frame_id=1
            )
            writer.close()
            segments = LocalSegmentIndex(recordings_root / "segment-index.sqlite3")
            self.addCleanup(segments.close)
            snapshots = LocalSnapshotStore(root / "snapshots")
            self.addCleanup(snapshots.close)
            expired = snapshots.save_snapshot(
                "front",
                b"expired",
                snapshot_id="snap-expired",
                event_id="evt-1",
                expires_at=150.0,
            )
            valid = snapshots.save_snapshot(
                "front",
                b"valid",
                snapshot_id="snap-valid",
                event_id="evt-2",
                expires_at=300.0,
            )
            policy = _AllowListPolicy({"viewer"})
            server = LocalMediaServer(
                "edge-a",
                segments=segments,
                recordings_root=recordings_root,
                snapshots=snapshots,
                access_policy=policy,
                clock=lambda: 200.0,
            )
            with server:
                base = server.base_url
                recording_part = (
                    "/media/locations/recordings/"
                    f"{urllib.parse.quote(segment.segment_id, safe='')}"
                )
                expired_part = (
                    "/media/locations/snapshots/"
                    f"{urllib.parse.quote(expired.snapshot_id, safe='')}"
                )
                valid_part = (
                    "/media/locations/snapshots/"
                    f"{urllib.parse.quote(valid.snapshot_id, safe='')}"
                )
                status, _, _ = _request(base + recording_part)
                self.assertEqual(status, 403)
                status, _, _ = _request(
                    base + recording_part,
                    headers={"X-Media-Subject": "intruder"},
                )
                self.assertEqual(status, 403)
                status, _, body = _request(
                    base + recording_part,
                    headers={"X-Media-Subject": "viewer"},
                )
                self.assertEqual(status, 200)
                recording_payload = json.loads(body)
                self.assertEqual(
                    recording_payload["location"]["media_id"],
                    f"recording:{segment.segment_id}",
                )
                self.assertTrue(recording_payload["location"]["available"])
                self.assertEqual(recording_payload["location"]["node_id"], "edge-a")

                status, _, body = _request(
                    base + expired_part,
                    headers={"X-Media-Subject": "viewer"},
                )
                self.assertEqual(status, 200)
                expired_payload = json.loads(body)
                self.assertFalse(expired_payload["location"]["available"])
                self.assertEqual(
                    expired_payload["location"]["unavailable_reason"], "expired"
                )
                status, _, body = _request(
                    base + valid_part,
                    headers={"X-Media-Subject": "viewer"},
                )
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(body)["location"]["available"])
                status, _, _ = _request(
                    base + "/media/locations/snapshots/missing",
                    headers={"X-Media-Subject": "viewer"},
                )
                self.assertEqual(status, 404)
                with self.assertRaises(MediaUnavailableError) as context:
                    server.resolve_media("snapshot", "snap-expired", subject="viewer")
                self.assertEqual(context.exception.reason, "expired")


if __name__ == "__main__":
    unittest.main()
