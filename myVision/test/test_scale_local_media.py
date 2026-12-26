"""Tests for local snapshots and the offline local media HTTP server."""

from __future__ import annotations

import json
import math
import unittest
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from myVision.scale.local_media import (
    DuplicateSnapshotError,
    InvalidLocalMediaError,
    LocalMediaClosedError,
    LocalMediaError,
    LocalMediaServer,
    LocalSnapshotStore,
)
from myVision.scale.local_state import LocalStateStore
from myVision.scale.media import (
    MediaLocation,
    MediaNotFoundError,
    MediaUnavailableError,
)
from myVision.scale.recording import LocalSegmentIndex, RecordingWriter


class _AllowListPolicy:
    def __init__(self, allowed: set[str]) -> None:
        self.allowed = allowed
        self.calls: list[tuple[str, str, str, bool]] = []

    def can_access(self, subject: str, location: MediaLocation) -> bool:
        self.calls.append(
            (
                subject,
                location.media_id,
                location.kind,
                location.available,
            )
        )
        return subject in self.allowed


def _request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(
        url,
        method=method,
        headers={} if headers is None else headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, dict(response.headers.items()), response.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


def _header(headers: dict[str, str], name: str) -> str | None:
    lowercase = name.lower()
    for key, value in headers.items():
        if key.lower() == lowercase:
            return value
    return None


class TestLocalMedia(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _recording_fixture(
        self,
        *,
        segment_seconds: float = 60.0,
    ) -> tuple[Path, LocalSegmentIndex, str, bytes]:
        root = self.root / "recordings"
        writer = RecordingWriter(
            "edge-a",
            epoch=4,
            root_dir=root,
            segment_seconds=segment_seconds,
        )
        first_chunk = b"recording-chunk-one-" * 40
        second_chunk = b"recording-chunk-two-" * 40
        first = writer.append_chunk(
            "front",
            first_chunk,
            timestamp=1000.0,
            duration=1.0,
            frame_id=1,
        )
        second = writer.append_chunk(
            "front",
            second_chunk,
            timestamp=1001.0,
            duration=1.0,
            frame_id=2,
        )
        self.assertEqual(first.segment_id, second.segment_id)
        segment_id = second.segment_id
        writer.close()
        index = LocalSegmentIndex(root / "segment-index.sqlite3")
        self.addCleanup(index.close)
        return root, index, segment_id, first_chunk + second_chunk

    def test_snapshot_store_persists_filters_and_atomic_files(self) -> None:
        root = self.root / "snapshots"
        store = LocalSnapshotStore(root)
        snapshot1 = store.save_snapshot(
            "cam-a",
            b"jpeg-data",
            snapshot_id="front-snap",
            event_id="evt-1",
            content_type="image/jpeg",
            created_at=2000.0,
            width=640,
            height=480,
        )
        snapshot2 = store.save_snapshot(
            "cam-b",
            b"png-data",
            snapshot_id="back-snap",
            content_type="image/png",
            created_at=2001.0,
        )
        snapshot3 = store.save_snapshot(
            "cam-a",
            b"second-jpeg",
            snapshot_id="front-snap-2",
            event_id="evt-2",
            created_at=2002.0,
        )
        self.assertTrue(snapshot1.path.endswith(".jpg"))
        self.assertTrue(snapshot2.path.endswith(".png"))
        self.assertEqual(store.resolve_path(snapshot1).read_bytes(), b"jpeg-data")
        self.assertFalse(
            store.resolve_path(snapshot1)
            .with_name(store.resolve_path(snapshot1).name + ".part")
            .exists()
        )
        self.assertEqual(store.get("front-snap"), snapshot1)
        self.assertIsNone(store.get("missing"))
        self.assertEqual(
            [item.snapshot_id for item in store.list_snapshots()],
            ["front-snap", "back-snap", "front-snap-2"],
        )
        self.assertEqual(
            [item.snapshot_id for item in store.list_snapshots(camera_id="cam-a")],
            ["front-snap", "front-snap-2"],
        )
        self.assertEqual(
            [item.snapshot_id for item in store.list_snapshots(event_id="evt-1")],
            ["front-snap"],
        )
        self.assertEqual(
            [
                item.snapshot_id
                for item in store.list_snapshots(
                    start_time=2000.0,
                    end_time=2001.0,
                )
            ],
            ["front-snap"],
        )
        self.assertEqual(
            [
                item.snapshot_id
                for item in store.list_snapshots(
                    start_time=2000.5,
                    end_time=2003.0,
                    limit=2,
                )
            ],
            ["back-snap", "front-snap-2"],
        )
        with self.assertRaises(DuplicateSnapshotError):
            store.save_snapshot("cam-a", b"duplicate", snapshot_id="front-snap")
        for kwargs in (
            {"camera_id": ""},
            {"camera_id": "cam-a", "data": b""},
            {"camera_id": "cam-a", "data": b"x", "snapshot_id": " "},
            {
                "camera_id": "cam-a",
                "data": b"x",
                "content_type": "",
            },
            {
                "camera_id": "cam-a",
                "data": b"x",
                "created_at": math.nan,
            },
            {
                "camera_id": "cam-a",
                "data": b"x",
                "width": 0,
            },
            {
                "camera_id": "cam-a",
                "data": b"x",
                "height": -1,
            },
            {
                "camera_id": "cam-a",
                "data": b"x",
                "expires_at": math.inf,
            },
        ):
            with self.subTest(kwargs=kwargs):
                camera = kwargs.pop("camera_id")
                data = kwargs.pop("data", b"x")
                with self.assertRaises(InvalidLocalMediaError):
                    store.save_snapshot(camera, data, **kwargs)
        with self.assertRaises(InvalidLocalMediaError):
            store.list_snapshots(limit=0)
        with self.assertRaises(InvalidLocalMediaError):
            store.resolve_path(replace(snapshot1, path="../escape.jpg"))
        store.close()
        self.assertTrue(store.closed)
        with self.assertRaises(LocalMediaClosedError):
            store.get("front-snap")

        reopened = LocalSnapshotStore(root)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.get("front-snap"), snapshot1)
        self.assertEqual(reopened.get("front-snap-2"), snapshot3)
        self.assertTrue(reopened.delete_snapshot("front-snap"))
        self.assertFalse(reopened.delete_snapshot("front-snap"))
        self.assertIsNone(reopened.get("front-snap"))
        self.assertFalse((root / snapshot1.path).exists())
        opened = LocalSnapshotStore(self.root / "new-snapshots")
        self.addCleanup(opened.close)
        with self.assertRaises(InvalidLocalMediaError):
            opened.resolve_path(replace(snapshot2, path="../../outside.png"))

    def test_offline_restart_serves_recording_and_snapshot(self) -> None:
        recordings_root, segments, segment_id, recording_payload = (
            self._recording_fixture()
        )
        segment = segments.get(segment_id)
        self.assertIsNotNone(segment)
        assert segment is not None

        snapshots_root = self.root / "snapshots"
        snapshot_store = LocalSnapshotStore(snapshots_root)
        snapshot_payload = b"local-snapshot-pixels" * 50
        snapshot = snapshot_store.save_snapshot(
            "front",
            snapshot_payload,
            snapshot_id="snap-offline",
            event_id="evt-9",
            content_type="image/png",
            created_at=1001.5,
            width=320,
            height=240,
        )
        snapshot_store.close()

        state_path = self.root / "state" / "local-state.sqlite3"
        with LocalStateStore(state_path) as state:
            state.save_config(
                {
                    "cameras": {
                        "front": {"record": {"enabled": True}},
                    }
                },
                version=7,
                etag='"cfg-7"',
                node_id="edge-a",
            )
            state.save_checkpoint("outbox", {"cursor": "0001"}, sequence=1)
            state.put_state(
                "node",
                "identity",
                {"node_id": "edge-a", "epoch": 4},
            )

        with LocalStateStore(state_path) as reopened_state:
            startup = reopened_state.startup_state(node_id="edge-a")
            self.assertIsNotNone(startup.config)
            assert startup.config is not None
            self.assertEqual(startup.config.version, 7)
            self.assertEqual(startup.config.etag, '"cfg-7"')
            self.assertEqual(
                startup.config.snapshot["cameras"]["front"]["record"]["enabled"],
                True,
            )
            self.assertEqual(startup.checkpoints[0].payload, {"cursor": "0001"})
            self.assertEqual(startup.state_entries[0].value["epoch"], 4)

        reopened_snapshots = LocalSnapshotStore(snapshots_root)
        self.addCleanup(reopened_snapshots.close)
        server = LocalMediaServer(
            "edge-a",
            segments=segments,
            recordings_root=recordings_root,
            snapshots=reopened_snapshots,
        )
        self.assertFalse(server.started)
        with self.assertRaises(LocalMediaError):
            _ = server.base_url
        with server:
            base_url = server.base_url
            self.assertGreater(server.port, 0)
            status, _, body = _request(f"{base_url}/healthz")
            self.assertEqual(status, 200)
            self.assertEqual(
                json.loads(body),
                {"status": "ok", "node_id": "edge-a"},
            )

            recording_url = (
                f"{base_url}/media/recordings/{urllib.parse.quote(segment_id, safe='')}"
            )
            status, headers, body = _request(recording_url)
            self.assertEqual(status, 200)
            self.assertEqual(body, recording_payload)
            self.assertEqual(_header(headers, "Content-Type"), "video/mp4")
            self.assertEqual(_header(headers, "Accept-Ranges"), "bytes")

            status, headers, body = _request(recording_url, method="HEAD")
            self.assertEqual(status, 200)
            self.assertEqual(body, b"")
            self.assertEqual(
                _header(headers, "Content-Length"),
                str(len(recording_payload)),
            )
            self.assertEqual(_header(headers, "Content-Type"), "video/mp4")

            status, headers, body = _request(
                recording_url,
                headers={"Range": "bytes=5-19"},
            )
            self.assertEqual(status, 206)
            self.assertEqual(body, recording_payload[5:20])
            self.assertEqual(
                _header(headers, "Content-Range"),
                f"bytes 5-19/{len(recording_payload)}",
            )
            self.assertEqual(_header(headers, "Content-Length"), "15")

            status, headers, body = _request(
                recording_url,
                headers={"Range": "bytes=-10"},
            )
            self.assertEqual(status, 206)
            self.assertEqual(body, recording_payload[-10:])
            self.assertEqual(
                _header(headers, "Content-Range"),
                f"bytes {len(recording_payload) - 10}-"
                f"{len(recording_payload) - 1}/{len(recording_payload)}",
            )

            status, headers, body = _request(
                recording_url,
                headers={"Range": "bytes=999999-"},
            )
            self.assertEqual(status, 416)
            self.assertEqual(body, b"")
            self.assertEqual(
                _header(headers, "Content-Range"),
                f"bytes */{len(recording_payload)}",
            )
            self.assertIsNone(
                _header(
                    _request(recording_url, method="HEAD")[1],
                    "Content-Range",
                )
            )

            snapshot_url = (
                f"{base_url}/media/snapshots/"
                f"{urllib.parse.quote(snapshot.snapshot_id, safe='')}"
            )
            status, headers, body = _request(snapshot_url)
            self.assertEqual(status, 200)
            self.assertEqual(body, snapshot_payload)
            self.assertEqual(_header(headers, "Content-Type"), "image/png")

            recording_location = server.media_location(
                "recording",
                segment.segment_id,
            )
            self.assertEqual(
                recording_location.media_id,
                f"recording:{segment.segment_id}",
            )
            self.assertEqual(recording_location.kind, "recording")
            self.assertEqual(recording_location.camera_id, "front")
            self.assertEqual(recording_location.node_id, "edge-a")
            self.assertTrue(recording_location.available)
            self.assertEqual(recording_location.uri, recording_url)
            snapshot_location = server.media_location(
                "snapshot",
                snapshot.snapshot_id,
            )
            self.assertEqual(
                snapshot_location.media_id,
                f"snapshot:{snapshot.snapshot_id}",
            )
            self.assertEqual(snapshot_location.kind, "snapshot")
            self.assertEqual(snapshot_location.uri, snapshot_url)
            self.assertTrue(snapshot_location.available)
            with self.assertRaises(MediaNotFoundError):
                server.media_location("recording", "missing-segment")
            with self.assertRaises(MediaNotFoundError):
                server.resolve_media("snapshot", "missing-snapshot")

            status, _, _ = _request(f"{base_url}/media/recordings/missing")
            self.assertEqual(status, 404)
            status, _, _ = _request(f"{base_url}/media/snapshots/missing")
            self.assertEqual(status, 404)
        self.assertFalse(server.started)
        server.stop()

        restarted_snapshots = LocalSnapshotStore(snapshots_root)
        self.addCleanup(restarted_snapshots.close)
        with LocalMediaServer(
            "edge-a",
            segments=segments,
            recordings_root=recordings_root,
            snapshots=restarted_snapshots,
        ) as restarted:
            status, _, body = _request(
                f"{restarted.base_url}/media/recordings/"
                f"{urllib.parse.quote(segment_id, safe='')}"
            )
            self.assertEqual(status, 200)
            self.assertEqual(body, recording_payload)
            status, _, body = _request(
                f"{restarted.base_url}/media/snapshots/"
                f"{urllib.parse.quote(snapshot.snapshot_id, safe='')}"
            )
            self.assertEqual(status, 200)
            self.assertEqual(body, snapshot_payload)

    def test_access_policy_expiry_missing_files_and_validation(self) -> None:
        recordings_root, segments, segment_id, recording_payload = (
            self._recording_fixture()
        )
        snapshots_root = self.root / "snapshots"
        snapshots = LocalSnapshotStore(snapshots_root)
        self.addCleanup(snapshots.close)
        snapshot = snapshots.save_snapshot(
            "front",
            b"snapshot-expiring",
            snapshot_id="snap-expiring",
            content_type="image/jpeg",
            created_at=1000.0,
            expires_at=150.0,
        )
        valid_snapshot = snapshots.save_snapshot(
            "front",
            b"snapshot-valid",
            snapshot_id="snap-valid",
            content_type="image/jpeg",
            created_at=1000.0,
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
        self.addCleanup(server.stop)

        recording_url_part = (
            f"/media/recordings/{urllib.parse.quote(segment_id, safe='')}"
        )
        snapshot_url_part = (
            f"/media/snapshots/{urllib.parse.quote(snapshot.snapshot_id, safe='')}"
        )
        valid_snapshot_part = (
            f"/media/snapshots/"
            f"{urllib.parse.quote(valid_snapshot.snapshot_id, safe='')}"
        )
        with server:
            base = server.base_url
            status, _, _ = _request(base + recording_url_part)
            self.assertEqual(status, 403)
            status, _, _ = _request(
                base + recording_url_part,
                headers={"X-Media-Subject": "intruder"},
            )
            self.assertEqual(status, 403)
            status, _, body = _request(
                base + recording_url_part,
                headers={"X-Media-Subject": "viewer"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(body, recording_payload)
            status, _, body = _request(
                base
                + recording_url_part
                + "?"
                + urllib.parse.urlencode({"subject": "viewer"}),
            )
            self.assertEqual(status, 200)
            self.assertEqual(body, recording_payload)
            status, _, _ = _request(
                base + snapshot_url_part,
                headers={"X-Media-Subject": "viewer"},
            )
            self.assertEqual(status, 410)
            status, _, body = _request(
                base + valid_snapshot_part,
                headers={"X-Media-Subject": "viewer"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(body, b"snapshot-valid")
            status, _, _ = _request(
                base + snapshot_url_part,
                headers={"X-Media-Subject": "intruder"},
            )
            self.assertEqual(status, 403)
            self.assertIn(
                "snapshot:snap-expiring",
                {call[1] for call in policy.calls},
            )

            with self.assertRaises(MediaUnavailableError) as context:
                server.resolve_media(
                    "snapshot",
                    "snap-expiring",
                    subject="viewer",
                )
            self.assertEqual(context.exception.reason, "expired")

            recording = segments.get(segment_id)
            assert recording is not None
            recording_path = recordings_root / recording.path
            recording_path.unlink()
            status, _, _ = _request(
                base + recording_url_part,
                headers={"X-Media-Subject": "viewer"},
            )
            self.assertEqual(status, 410)
            with self.assertRaises(MediaUnavailableError) as file_context:
                server.resolve_media(
                    "recording",
                    segment_id,
                    subject="viewer",
                )
            self.assertEqual(file_context.exception.reason, "file_missing")

            with self.assertRaises(InvalidLocalMediaError):
                server.resolve_media("invalid-kind", segment_id, subject="viewer")
            with self.assertRaises(InvalidLocalMediaError):
                LocalMediaServer(
                    "",
                    segments=segments,
                    recordings_root=recordings_root,
                )
            with self.assertRaises(InvalidLocalMediaError):
                LocalMediaServer(
                    "edge-a",
                    segments=segments,
                    recordings_root=recordings_root,
                    port=70000,
                )

    def test_reset_all_snapshots_removes_files_leftovers_and_index_rows(self) -> None:
        store = LocalSnapshotStore(self.root / "snapshots")
        self.addCleanup(store.close)
        first = store.save_snapshot("front", b"snapshot-one", event_id="evt-1")
        second = store.save_snapshot("back", b"snapshot-two", event_id="evt-2")
        first_path = store.resolve_path(first)
        second_path = store.resolve_path(second)
        leftover = second_path.with_name("leftover.jpg.part")
        leftover.write_bytes(b"partial")
        orphan = first_path.parent / "orphan.jpg"
        orphan.write_bytes(b"orphan")
        result = store.reset_all_snapshots()
        self.assertEqual(result.records_deleted, 2)
        self.assertEqual(result.files_deleted, 4)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(
            result.bytes_reclaimed,
            len(b"snapshot-one")
            + len(b"snapshot-two")
            + len(b"partial")
            + len(b"orphan"),
        )
        self.assertIsNone(result.error)
        self.assertEqual(store.list_snapshots(), ())
        self.assertFalse(first_path.exists())
        self.assertFalse(second_path.exists())
        self.assertFalse(leftover.exists())
        self.assertFalse(orphan.exists())
        self.assertTrue(store.root_dir.is_dir())
        self.assertTrue(store.index_path.exists())
        created = store.save_snapshot("front", b"after-reset")
        self.assertEqual(store.get(created.snapshot_id), created)

    def test_reset_snapshots_for_events_handles_many_event_ids(self) -> None:
        store = LocalSnapshotStore(self.root / "snapshots")
        self.addCleanup(store.close)
        target = store.save_snapshot("front", b"snapshot-one", event_id="evt-1")
        kept = store.save_snapshot("back", b"snapshot-two", event_id="evt-keep")
        target_path = store.resolve_path(target)
        kept_path = store.resolve_path(kept)
        event_ids = [f"evt-{index}" for index in range(33000)]
        result = store.reset_snapshots_for_events(event_ids)
        self.assertEqual(result.records_deleted, 1)
        self.assertEqual(result.files_deleted, 1)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.bytes_reclaimed, len(b"snapshot-one"))
        self.assertIsNone(result.error)
        self.assertFalse(target_path.exists())
        self.assertIsNone(store.get(target.snapshot_id))
        self.assertTrue(kept_path.exists())
        self.assertEqual(store.get(kept.snapshot_id), kept)

    def test_server_start_stop_and_empty_streams(self) -> None:
        recordings_root = self.root / "empty-recordings"
        writer = RecordingWriter("edge-a", 0, recordings_root)
        writer.close()
        segments = LocalSegmentIndex(recordings_root / "segment-index.sqlite3")
        self.addCleanup(segments.close)
        server = LocalMediaServer(
            "edge-a",
            segments=segments,
            recordings_root=recordings_root,
        )
        self.assertEqual(server.host, "127.0.0.1")
        self.assertEqual(server.port, 0)
        self.assertFalse(server.started)
        server.stop()
        url = server.start()
        try:
            self.assertTrue(server.started)
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            self.assertEqual(url, server.base_url)
            status, _, body = _request(f"{url}/healthz")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["status"], "ok")
        finally:
            server.stop()
        self.assertFalse(server.started)
        server.close()
        with self.assertRaises(LocalMediaError):
            _ = server.base_url


if __name__ == "__main__":
    unittest.main()
