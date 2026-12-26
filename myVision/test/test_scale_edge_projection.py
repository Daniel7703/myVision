"""Tests for edge ingest projection and lazy edge media materialization."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from peewee import SqliteDatabase

from myVision.config import FrigateConfig
from myVision.const import RECORD_DIR
from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale import edge_media
from myVision.scale.edge_projection import EdgeIngestProjector
from myVision.scale.ingest import (
    BatchIngestStatus,
    IdempotentBatchIngestor,
    IngestItemKind,
    IngestItemStatus,
)
from myVision.scale.media import MediaLocation
from myVision.scale.media_index import SqliteMediaLocator


def _test_config() -> FrigateConfig:
    return FrigateConfig(
        **{
            "mqtt": {"host": "mqtt"},
            "objects": {
                "track": ["person"],
                "filters": {"person": {"min_score": 0.6}},
            },
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"width": 1920, "height": 1080, "fps": 5},
                    "objects": {
                        "track": ["person", "car"],
                        "filters": {
                            "person": {"min_score": 0.6},
                            "car": {"min_score": 0.5},
                        },
                    },
                    "review": {
                        "alerts": {"labels": ["person"], "required_zones": []},
                        "detections": {"labels": ["person", "car"]},
                    },
                },
                "disabled_cam": {
                    "enabled": False,
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.2:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"width": 1920, "height": 1080, "fps": 5},
                },
            },
        }
    )


def _event_payload(
    raw_event_id: str,
    *,
    camera_id: str = "front_door",
    label: str = "person",
    score: float = 0.8,
    start_time: float = 100.0,
    end_time: float = 101.0,
    objects: list[dict] | None = None,
    snapshot_id: str | None = None,
    recording_segment_id: str | None = None,
) -> dict:
    if objects is None:
        objects = [
            {
                "label": label,
                "score": score,
                "confidence": score,
                "box": [100.0, 200.0, 300.0, 400.0],
            }
        ]
    payload: dict = {
        "event_id": raw_event_id,
        "camera_id": camera_id,
        "label": label,
        "objects": objects,
        "start_time": start_time,
        "end_time": end_time,
        "created_at": start_time,
        "node_id": "edge-2",
        "site_id": "site-a",
        "frame_id": f"frame-{raw_event_id}",
    }
    if snapshot_id is not None:
        payload["snapshot_id"] = snapshot_id
    if recording_segment_id is not None:
        payload["recording_segment_id"] = recording_segment_id
    return payload


class EdgeProjectionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        self.db_path = os.path.join(self._temp_dir.name, "control.db")
        db = SqliteDatabase(self.db_path)
        db.bind(
            [Event, Recordings, ReviewSegment], bind_refs=False, bind_backrefs=False
        )
        db.create_tables([Event, Recordings, ReviewSegment])
        db.close()
        self.config = _test_config()
        self.locator = SqliteMediaLocator(self.db_path)
        self.addCleanup(self.locator.close)
        self.projector = EdgeIngestProjector(
            self.config,
            self.locator,
            database_path=self.db_path,
            clock=lambda: 1000.0,
        )
        self.addCleanup(self.projector.close)

    def _rows(self, query: str, params: tuple = ()) -> list[sqlite3.Row]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(query, params).fetchall()
        finally:
            connection.close()


class TestEdgeEventProjection(EdgeProjectionTestCase):
    def test_aggregates_session_and_filters_objects(self) -> None:
        self.assertTrue(
            self.projector.apply_event(
                _event_payload(
                    "raw-1",
                    score=0.7,
                    start_time=100.0,
                    end_time=101.0,
                    snapshot_id="snap-1",
                )
            )
        )
        self.assertTrue(
            self.projector.apply_event(
                _event_payload(
                    "raw-2",
                    score=0.9,
                    start_time=110.0,
                    end_time=112.0,
                    snapshot_id="snap-2",
                )
            )
        )
        events = self._rows(
            "SELECT * FROM event WHERE detector_type = 'edge' ORDER BY start_time"
        )
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertTrue(event["id"].startswith("100.000000-"))
        self.assertLessEqual(len(event["id"]), 30)
        self.assertEqual(event["camera"], "front_door")
        self.assertEqual(event["label"], "person")
        self.assertAlmostEqual(event["start_time"], 100.0)
        self.assertAlmostEqual(event["end_time"], 112.0)
        self.assertAlmostEqual(event["score"], 0.9)
        self.assertAlmostEqual(event["top_score"], 0.9)
        self.assertEqual(event["has_snapshot"], 1)
        self.assertEqual(event["detector_type"], "edge")
        self.assertEqual(event["model_type"], "edge")

        import json

        data = json.loads(event["data"])
        self.assertEqual(data["source"], "edge")
        self.assertEqual(data["objects"], ["person"])
        self.assertEqual(data["representative_event_id"], "raw-2")
        self.assertEqual(data["snapshot_id"], "snap-2")
        self.assertEqual(data["frame_count"], 2)
        self.assertEqual(data["max_severity"], "alert")
        self.assertEqual(len(data["edge_objects"]), 1)
        self.assertAlmostEqual(data["box"][0], 100.0 / 1920.0, places=6)
        self.assertAlmostEqual(data["box"][1], 200.0 / 1080.0, places=6)
        self.assertAlmostEqual(data["box"][2], 200.0 / 1920.0, places=6)
        self.assertAlmostEqual(data["box"][3], 200.0 / 1080.0, places=6)

        reviews = self._rows("SELECT * FROM reviewsegment")
        self.assertEqual(len(reviews), 1)
        review = reviews[0]
        self.assertTrue(review["id"].startswith("100.000000-r"))
        self.assertLessEqual(len(review["id"]), 30)
        self.assertEqual(review["severity"], "alert")
        self.assertEqual(
            review["thumb_path"], f"api/events/{event['id']}/thumbnail.webp"
        )
        self.assertFalse(review["thumb_path"].startswith("/"))
        review_data = json.loads(review["data"])
        self.assertEqual(review_data["detections"], [event["id"]])
        self.assertEqual(review_data["objects"], ["person"])
        self.assertEqual(review_data["classification_state_changes"], [])
        self.assertEqual(review_data["snapshot_id"], "snap-2")

        aliases = self._rows(
            "SELECT raw_event_id, event_id FROM scale_edge_event_aliases "
            "ORDER BY raw_event_id"
        )
        self.assertEqual(
            [(row["raw_event_id"], row["event_id"]) for row in aliases],
            [("raw-1", event["id"]), ("raw-2", event["id"])],
        )

        # Replaying an already projected raw event is a no-op.
        self.assertTrue(self.projector.apply_event(_event_payload("raw-1", score=0.7)))
        self.assertEqual(
            json.loads(
                self._rows("SELECT data FROM event WHERE id = ?", (event["id"],))[0][
                    "data"
                ]
            )["frame_count"],
            2,
        )

    def test_skips_untracked_low_score_disabled_and_unknown_cameras(self) -> None:
        self.assertFalse(
            self.projector.apply_event(_event_payload("low-score", score=0.5))
        )
        self.assertFalse(
            self.projector.apply_event(
                _event_payload(
                    "untracked",
                    label="cup",
                    objects=[{"label": "cup", "score": 0.99, "box": [0, 0, 1, 1]}],
                )
            )
        )
        self.assertFalse(
            self.projector.apply_event(
                _event_payload("disabled", camera_id="disabled_cam", score=0.9)
            )
        )
        self.assertFalse(
            self.projector.apply_event(
                _event_payload("unknown", camera_id="missing_cam", score=0.9)
            )
        )
        self.assertEqual(self._rows("SELECT id FROM event"), [])
        self.assertEqual(self._rows("SELECT id FROM reviewsegment"), [])

    def test_prefers_tracked_payload_label_and_uses_highest_candidate(self) -> None:
        self.assertTrue(
            self.projector.apply_event(
                _event_payload(
                    "car-event",
                    label="car",
                    objects=[
                        {"label": "person", "score": 0.95, "box": [0, 0, 100, 100]},
                        {"label": "car", "score": 0.7, "box": [0, 0, 200, 100]},
                    ],
                )
            )
        )
        event = self._rows("SELECT label FROM event")[0]
        self.assertEqual(event["label"], "car")

        # Without a payload label match, the highest scoring tracked object wins.
        self.assertTrue(
            self.projector.apply_event(
                _event_payload(
                    "other-label",
                    label="cup",
                    start_time=200.0,
                    end_time=201.0,
                    objects=[
                        {"label": "cup", "score": 0.99, "box": [0, 0, 10, 10]},
                        {"label": "person", "score": 0.8, "box": [0, 0, 100, 100]},
                        {"label": "car", "score": 0.75, "box": [0, 0, 100, 100]},
                    ],
                )
            )
        )
        labels = sorted(row["label"] for row in self._rows("SELECT label FROM event"))
        self.assertEqual(labels, ["car", "person"])

    def test_review_data_is_empty_list_and_payload_label_fallback(self) -> None:
        payload = _event_payload(
            "label-only",
            label="person",
            score=0.8,
            objects=[],
        )
        payload["score"] = 0.8
        self.assertTrue(self.projector.apply_event(payload))
        review = self._rows("SELECT data FROM reviewsegment")[0]
        import json

        data = json.loads(review["data"])
        self.assertEqual(data["classification_state_changes"], [])
        self.assertEqual(data["objects"], ["person"])

    def test_preserves_genai_metadata_on_followup_event(self) -> None:
        import json

        self.assertTrue(
            self.projector.apply_event(
                _event_payload(
                    "raw-1",
                    start_time=100.0,
                    end_time=101.0,
                    snapshot_id="snap-1",
                )
            )
        )
        review = self._rows("SELECT id, data FROM reviewsegment")[0]
        review_data = json.loads(review["data"])
        review_data["metadata"] = {"title": "Person at the door"}
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute(
                "UPDATE reviewsegment SET data = ? WHERE id = ?",
                (json.dumps(review_data), review["id"]),
            )
            connection.commit()
        finally:
            connection.close()

        self.assertTrue(
            self.projector.apply_event(
                _event_payload(
                    "raw-2",
                    start_time=105.0,
                    end_time=106.0,
                )
            )
        )
        updated = self._rows(
            "SELECT data FROM reviewsegment WHERE id = ?", (review["id"],)
        )[0]
        updated_data = json.loads(updated["data"])
        self.assertEqual(updated_data["metadata"], {"title": "Person at the door"})
        self.assertEqual(updated_data["snapshot_id"], "snap-1")
        self.assertEqual(updated_data["source"], "edge")

    def test_snapshot_before_event_backfills_media_event_id(self) -> None:
        snapshot_payload = {
            "snapshot_id": "snap-early",
            "media_id": "snapshot:snap-early",
            "event_id": "raw-early",
            "camera_id": "front_door",
            "node_id": "edge-2",
            "kind": "snapshot",
            "uri": "http://192.168.1.50:5002/media/snapshots/snap-early",
            "available": True,
        }
        self.assertTrue(self.projector.apply_snapshot(snapshot_payload))
        location = self.locator.get("snapshot:snap-early")
        self.assertIsNotNone(location)
        assert location is not None
        self.assertEqual(location.event_id, "raw-early")

        self.assertTrue(
            self.projector.apply_event(
                _event_payload("raw-early", snapshot_id="snap-early", score=0.8)
            )
        )
        event_id = self._rows("SELECT id FROM event")[0]["id"]
        location = self.locator.get("snapshot:snap-early")
        self.assertIsNotNone(location)
        assert location is not None
        self.assertEqual(location.event_id, event_id)
        self.assertEqual(
            location.uri, "http://192.168.1.50:5002/media/snapshots/snap-early"
        )

        import json

        event_data = json.loads(
            self._rows("SELECT data FROM event WHERE id = ?", (event_id,))[0]["data"]
        )
        self.assertEqual(event_data["snapshot_id"], "snap-early")
        self.assertEqual(
            event_data["snapshot_uri"],
            "http://192.168.1.50:5002/media/snapshots/snap-early",
        )
        review_data = json.loads(
            self._rows("SELECT data FROM reviewsegment")[0]["data"]
        )
        self.assertEqual(review_data["snapshot_id"], "snap-early")

    def test_recording_projection_links_overlapping_edge_event(self) -> None:
        self.assertTrue(
            self.projector.apply_event(
                _event_payload("raw-rec", start_time=100.0, end_time=105.0)
            )
        )
        event_id = self._rows("SELECT id FROM event")[0]["id"]
        segment_id = "edge-2:front_door:main:1:000001"
        recording_payload = {
            "segment_id": segment_id,
            "media_id": f"recording:{segment_id}",
            "node_id": "edge-2",
            "owner_node_id": "edge-2",
            "camera_id": "front_door",
            "stream_type": "main",
            "path": "edge-2/front_door/main/100-1-000001.mp4",
            "start_time": 99.0,
            "end_time": 110.0,
            "duration": 11.0,
            "size_bytes": 2 * 1024 * 1024,
            "state": "sealed",
            "uri": (
                "http://192.168.1.50:5002/media/recordings/"
                "edge-2%3Afront_door%3Amain%3A1%3A000001"
            ),
        }
        self.assertTrue(self.projector.apply_recording(recording_payload))
        recordings = self._rows("SELECT * FROM recordings")
        self.assertEqual(len(recordings), 1)
        recording = recordings[0]
        self.assertEqual(recording["id"], segment_id)
        self.assertEqual(recording["camera"], "front_door")
        self.assertEqual(
            recording["path"],
            os.path.join(RECORD_DIR, "edge-2/front_door/main/100-1-000001.mp4"),
        )
        self.assertEqual(recording["stream_type"], "main")
        self.assertAlmostEqual(recording["segment_size"], 2.0)

        event = self._rows(
            "SELECT has_clip, data FROM event WHERE id = ?", (event_id,)
        )[0]
        self.assertEqual(event["has_clip"], 1)
        import json

        data = json.loads(event["data"])
        self.assertEqual(data["recording_segment_id"], segment_id)

        location = self.locator.get(f"recording:{segment_id}")
        self.assertIsNotNone(location)
        assert location is not None
        self.assertEqual(location.camera_id, "front_door")
        self.assertEqual(location.node_id, "edge-2")
        self.assertEqual(location.kind, "recording")
        self.assertTrue(location.available)


class TestEdgeIngestApplierSemantics(unittest.TestCase):
    def test_applier_failure_is_not_persisted_and_duplicates_skip_applier(self) -> None:
        calls: list[str] = []

        def event_applier(payload: dict) -> bool:
            marker = payload.get("marker")
            calls.append(str(marker))
            if marker == "fail":
                raise RuntimeError("boom")
            return False

        ingestor = IdempotentBatchIngestor(
            ":memory:", appliers={IngestItemKind.EVENT: event_applier}
        )
        self.addCleanup(ingestor.close)
        items = [
            {
                "item_id": "item-ok",
                "idempotency_key": "idem-ok",
                "kind": "event",
                "payload": {"marker": "ok"},
            },
            {
                "item_id": "item-fail",
                "idempotency_key": "idem-fail",
                "kind": "event",
                "payload": {"marker": "fail"},
            },
            {
                "item_id": "item-false",
                "idempotency_key": "idem-false",
                "kind": "event",
                "payload": {"marker": "false"},
            },
        ]
        result = ingestor.ingest_batch("edge-a", items)
        self.assertIs(result.status, BatchIngestStatus.PARTIAL_FAILURE)
        self.assertEqual(result.applied, 2)
        self.assertEqual(result.failed, 1)
        self.assertEqual(
            [item.status for item in result.results],
            [
                IngestItemStatus.APPLIED,
                IngestItemStatus.FAILED,
                IngestItemStatus.APPLIED,
            ],
        )
        self.assertEqual(calls, ["ok", "fail", "false"])
        self.assertIsNotNone(ingestor.get_item("item-ok"))
        self.assertIsNone(ingestor.get_item("item-fail"))
        self.assertIsNotNone(ingestor.get_item("item-false"))

        duplicate = ingestor.ingest_batch("edge-a", items)
        self.assertIs(duplicate.status, BatchIngestStatus.PARTIAL_FAILURE)
        self.assertEqual(duplicate.duplicates, 2)
        self.assertEqual(duplicate.failed, 1)
        self.assertEqual(calls, ["ok", "fail", "false", "fail"])

        conflict = ingestor.ingest_batch(
            "edge-a",
            [
                {
                    "item_id": "item-ok",
                    "idempotency_key": "idem-ok",
                    "kind": "event",
                    "payload": {"marker": "different"},
                }
            ],
        )
        self.assertIs(conflict.status, BatchIngestStatus.FAILED)
        self.assertEqual(calls, ["ok", "fail", "false", "fail"])


class _FakeResponse:
    def __init__(self, data: bytes, status: int = 200) -> None:
        self._data = data
        self.status = status
        self._read = False

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args) -> None:
        return None

    def read(self, _size: int = -1) -> bytes:
        if self._read:
            return b""
        self._read = True
        return self._data


class TestEdgeMediaMaterialization(unittest.TestCase):
    def setUp(self) -> None:
        self._temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_dir.cleanup)
        self.root = Path(self._temp_dir.name)
        self.clips_dir = self.root / "clips"
        self.thumb_dir = self.root / "thumbs"
        self.locator = SqliteMediaLocator(":memory:")
        self.addCleanup(self.locator.close)
        self._clips_patch = patch.object(edge_media, "CLIPS_DIR", str(self.clips_dir))
        self._thumbs_patch = patch.object(edge_media, "THUMB_DIR", str(self.thumb_dir))
        self._clips_patch.start()
        self._thumbs_patch.start()
        self.addCleanup(self._clips_patch.stop)
        self.addCleanup(self._thumbs_patch.stop)

    def test_recording_snapshot_and_thumbnail_materialization(self) -> None:
        segment_id = "edge-2:front_door:main:1:000001"
        recording_path = self.root / "recordings" / "segment.mp4"
        self.locator.put(
            MediaLocation(
                media_id=f"recording:{segment_id}",
                event_id="event-1",
                camera_id="front_door",
                kind="recording",
                node_id="edge-2",
                uri="http://192.168.1.50:5002/media/recordings/segment",
                available=True,
            )
        )
        recording = SimpleNamespace(
            id=segment_id,
            path=str(recording_path),
            camera="front_door",
        )
        requests: list[str] = []

        def fake_urlopen(request, timeout=30.0):
            requests.append(request.full_url)
            return _FakeResponse(b"video-bytes")

        with patch.object(edge_media.urllib.request, "urlopen", fake_urlopen):
            self.assertTrue(
                edge_media.materialize_edge_recording(self.locator, recording)
            )
            self.assertEqual(recording_path.read_bytes(), b"video-bytes")
            self.assertEqual(len(requests), 1)
            # Existing local files are reused without downloading again.
            self.assertTrue(
                edge_media.materialize_edge_recording(self.locator, recording)
            )
            self.assertEqual(len(requests), 1)

        snapshot_id = "snap-1"
        event_id = "100.000000-abcdef"
        image = np.zeros((16, 16, 3), dtype=np.uint8)
        image[:, :] = (20, 120, 220)
        success, encoded = cv2.imencode(".jpg", image)
        self.assertTrue(success)
        jpg_bytes = encoded.tobytes()
        self.locator.put(
            MediaLocation(
                media_id=f"snapshot:{snapshot_id}",
                event_id=event_id,
                camera_id="front_door",
                kind="snapshot",
                node_id="edge-2",
                uri="http://192.168.1.50:5002/media/snapshots/snap-1",
                available=True,
            )
        )
        event = SimpleNamespace(
            id=event_id,
            camera="front_door",
            data={"snapshot_id": snapshot_id},
        )

        def fake_snapshot_urlopen(request, timeout=30.0):
            requests.append(request.full_url)
            return _FakeResponse(jpg_bytes)

        with patch.object(edge_media.urllib.request, "urlopen", fake_snapshot_urlopen):
            snapshot_path = edge_media.materialize_edge_event_snapshot(
                self.locator, event
            )
            self.assertIsNotNone(snapshot_path)
            assert snapshot_path is not None
            self.assertEqual(
                snapshot_path, self.clips_dir / f"front_door-{event_id}.jpg"
            )
            self.assertEqual(snapshot_path.read_bytes(), jpg_bytes)

            thumbnail_path = edge_media.materialize_edge_event_thumbnail(
                self.locator, event
            )
            self.assertIsNotNone(thumbnail_path)
            assert thumbnail_path is not None
            self.assertEqual(
                thumbnail_path, self.thumb_dir / "front_door" / f"{event_id}.webp"
            )
            self.assertTrue(thumbnail_path.is_file())
            self.assertGreater(thumbnail_path.stat().st_size, 0)
            decoded = cv2.imread(str(thumbnail_path))
            self.assertIsNotNone(decoded)

    def test_unavailable_media_is_not_downloaded(self) -> None:
        self.locator.put(
            MediaLocation(
                media_id="snapshot:unavailable",
                event_id="event-1",
                camera_id="front_door",
                kind="snapshot",
                node_id="edge-2",
                uri="http://192.168.1.50:5002/media/snapshots/unavailable",
                available=False,
                unavailable_reason="evicted",
            )
        )
        event = SimpleNamespace(
            id="event-1",
            camera="front_door",
            data={"snapshot_id": "unavailable"},
        )
        with patch.object(
            edge_media.urllib.request,
            "urlopen",
            side_effect=AssertionError("should not download"),
        ):
            self.assertIsNone(
                edge_media.materialize_edge_event_snapshot(self.locator, event)
            )
            self.assertIsNone(
                edge_media.materialize_edge_event_thumbnail(self.locator, event)
            )


if __name__ == "__main__":
    unittest.main()
