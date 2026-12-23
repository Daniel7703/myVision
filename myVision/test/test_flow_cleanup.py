"""Tests for flow count retention cleanup."""

import datetime
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace

from peewee import SqliteDatabase

from myVision.config import CameraConfig, RecordConfig
from myVision.events.cleanup import EventCleanup
from myVision.models import FlowCount

TEMP_DIR = tempfile.mkdtemp(prefix="frigate-flow-cleanup-test-")
DATABASE = SqliteDatabase(os.path.join(TEMP_DIR, "flow-cleanup.db"))


def camera_config(name: str, **overrides) -> CameraConfig:
    config = {
        "name": name,
        "ffmpeg": {
            "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
        },
        "detect": {"height": 1080, "width": 1920, "fps": 5},
    }
    config.update(overrides)
    return CameraConfig(**config)


def naive_utc_days_ago(days: float) -> datetime.datetime:
    moment = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=days)
    return moment.replace(tzinfo=None)


def flow_row(
    camera: str,
    bucket_start: datetime.datetime,
    direction: str = "in",
    count: int = 1,
) -> None:
    FlowCount.insert(
        id=f"{camera}-{direction}-{bucket_start.isoformat()}",
        camera=camera,
        line="gate",
        direction=direction,
        label="person",
        bucket_start=bucket_start,
        count=count,
    ).execute()


class TestFlowCountCleanup(unittest.TestCase):
    def setUp(self) -> None:
        DATABASE.bind([FlowCount])
        DATABASE.connect(reuse_if_open=True)
        DATABASE.create_tables([FlowCount])
        FlowCount.delete().execute()

    def tearDown(self) -> None:
        DATABASE.drop_tables([FlowCount])
        DATABASE.close()

    def cleanup_for(self, cameras: dict[str, CameraConfig]) -> EventCleanup:
        config = SimpleNamespace(cameras=cameras, record=RecordConfig())
        return EventCleanup(config, threading.Event(), None)  # type: ignore[arg-type]

    def test_expires_rows_past_recording_retention(self) -> None:
        camera = camera_config(
            "gate",
            record={
                "continuous": {"days": 3},
                "motion": {"days": 4},
                "alerts": {"retain": {"days": 10}},
                "detections": {"retain": {"days": 5}},
            },
        )
        flow_row("gate", naive_utc_days_ago(9))
        flow_row("gate", naive_utc_days_ago(11))

        self.cleanup_for({"gate": camera}).expire_flow_counts()

        rows = list(FlowCount.select())

        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0].bucket_start, naive_utc_days_ago(10))

    def test_explicit_retention_overrides_recording_retention(self) -> None:
        camera = camera_config(
            "gate",
            flow_counting={"retention_days": 2},
            record={"alerts": {"retain": {"days": 30}}},
        )
        flow_row("gate", naive_utc_days_ago(1))
        flow_row("gate", naive_utc_days_ago(3))

        self.cleanup_for({"gate": camera}).expire_flow_counts()

        rows = list(FlowCount.select())

        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0].bucket_start, naive_utc_days_ago(2))

    def test_removed_camera_uses_global_retention(self) -> None:
        camera = camera_config("gate", record={"alerts": {"retain": {"days": 3}}})
        flow_row("gate", naive_utc_days_ago(1))
        flow_row("gone", naive_utc_days_ago(11))

        self.cleanup_for({"gate": camera}).expire_flow_counts()

        cameras = sorted(row.camera for row in FlowCount.select())

        self.assertEqual(cameras, ["gate"])


if __name__ == "__main__":
    unittest.main()
