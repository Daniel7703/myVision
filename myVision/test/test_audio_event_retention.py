"""Tests for configurable audio event recording retention."""

import datetime
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from peewee import SqliteDatabase
from pydantic import ValidationError

from myVision.config import FrigateConfig
from myVision.events.cleanup import EventCleanup
from myVision.models import Event, Previews, Recordings, ReviewSegment, UserReviewStatus
from myVision.record.cleanup import RecordingCleanup
from myVision.record.maintainer import RecordingMaintainer


def _config(
    record: dict | None = None,
    global_record: dict | None = None,
) -> FrigateConfig:
    data: dict = {
        "mqtt": {"host": "mqtt"},
        "cameras": {
            "front_door": {
                "ffmpeg": {
                    "inputs": [
                        {
                            "path": "rtsp://10.0.0.1:554/video",
                            "roles": ["detect", "record"],
                        }
                    ]
                },
                "record": record or {},
            }
        },
    }
    if global_record is not None:
        data["record"] = global_record
    return FrigateConfig(**data)


class TestAudioEventRetentionConfig(unittest.TestCase):
    def test_defaults_disabled(self):
        config = _config()

        assert config.record.audio_events.enabled is False
        assert config.cameras["front_door"].record.audio_events.enabled is False
        assert config.cameras["front_door"].record.audio_events.days == 10

    def test_global_config_propagates_and_camera_overrides(self):
        config = _config(
            record={"audio_events": {"enabled": True, "days": 4}},
            global_record={"audio_events": {"enabled": True, "days": 20}},
        )

        assert config.cameras["front_door"].record.audio_events.enabled is True
        assert config.cameras["front_door"].record.audio_events.days == 4

    def test_enabled_requires_positive_days(self):
        with self.assertRaises(ValidationError):
            _config(record={"audio_events": {"enabled": True, "days": 0}})


class TestMaintainerAudioEventOverlap(unittest.IsolatedAsyncioTestCase):
    def _build_maintainer(self, config: FrigateConfig) -> RecordingMaintainer:
        maintainer = RecordingMaintainer.__new__(RecordingMaintainer)
        maintainer.config = config
        maintainer.end_time_cache = {}
        maintainer.object_recordings_info = defaultdict(list)
        maintainer.audio_recordings_info = defaultdict(list)
        maintainer.drop_segment = MagicMock()
        maintainer.move_segment = AsyncMock(return_value=None)
        maintainer.recordings_publisher = MagicMock()
        return maintainer

    async def _validate(
        self,
        maintainer: RecordingMaintainer,
        audio_events: list,
    ) -> None:
        now = datetime.datetime.now(datetime.UTC)
        start_time = now - datetime.timedelta(seconds=20)
        end_time = now - datetime.timedelta(seconds=10)
        cache_path = "/tmp/cache/test_cam@20260417150000+0000.mp4"
        maintainer.end_time_cache = {
            cache_path: (end_time, 10.0, False, None, None, None, [], None)
        }
        maintainer.object_recordings_info["front_door"] = [
            (now.timestamp(), [], [], [])
        ]

        await maintainer.validate_and_move_segment(
            "front_door",
            reviews=[],
            recording={
                "start_time": start_time,
                "cache_path": cache_path,
                "stream_type": "main",
            },
            audio_events=audio_events,
        )

    async def test_overlapping_audio_event_keeps_segment(self):
        config = _config(
            record={
                "enabled": True,
                "continuous": {"days": 0},
                "motion": {"days": 0},
                "audio_events": {"enabled": True, "days": 10},
            }
        )
        maintainer = self._build_maintainer(config)
        now = datetime.datetime.now(datetime.UTC).timestamp()

        await self._validate(
            maintainer,
            [
                SimpleNamespace(
                    start_time=now - 15,
                    end_time=now - 5,
                )
            ],
        )

        maintainer.move_segment.assert_awaited_once()
        maintainer.drop_segment.assert_not_called()

    async def test_disabled_audio_retention_drops_segment(self):
        config = _config(
            record={
                "enabled": True,
                "continuous": {"days": 0},
                "motion": {"days": 0},
                "audio_events": {"enabled": False, "days": 10},
            }
        )
        maintainer = self._build_maintainer(config)
        now = datetime.datetime.now(datetime.UTC).timestamp()

        await self._validate(
            maintainer,
            [
                SimpleNamespace(
                    start_time=now - 15,
                    end_time=now - 5,
                )
            ],
        )

        maintainer.drop_segment.assert_called_once()
        maintainer.move_segment.assert_not_awaited()

    async def test_move_files_loads_audio_events_once_per_camera(self):
        config = _config(
            record={
                "enabled": True,
                "audio_events": {"enabled": True, "days": 10},
            }
        )
        camera_config = MagicMock()
        camera_config.record.enabled = True
        camera_config.record.sub.enabled = False
        camera_config.record.event_post_capture = 5
        camera_config.record.audio_events.enabled = True
        config.cameras["front_door"] = camera_config

        maintainer = self._build_maintainer(config)
        maintainer.requestor = MagicMock()
        maintainer.validate_and_move_segment = AsyncMock(return_value=None)

        db = SqliteDatabase(":memory:")
        with db.bind_ctx([Event, ReviewSegment]):
            db.create_tables([Event, ReviewSegment])
            now = datetime.datetime.now(datetime.UTC)
            cache_start = now - datetime.timedelta(seconds=60)
            Event.create(
                id="audio-event",
                label="speech",
                camera="front_door",
                start_time=cache_start.timestamp() - 5,
                end_time=cache_start.timestamp() + 5,
                top_score=0.8,
                score=0.8,
                false_positive=False,
                zones=[],
                thumbnail="",
                has_clip=True,
                has_snapshot=True,
                region=[],
                box=[],
                area=0,
                plus_id="",
                model_hash="",
                detector_type="cpu",
                model_type="ssd",
                data={"type": "audio"},
            )

            with tempfile.TemporaryDirectory() as cache_dir:
                name = cache_start.strftime("%Y%m%d%H%M%S%z")
                Path(cache_dir, f"front_door@{name}.mp4").touch()
                with (
                    patch("myVision.record.maintainer.CACHE_DIR", cache_dir),
                    patch(
                        "myVision.record.maintainer.psutil.process_iter",
                        return_value=[],
                    ),
                ):
                    await maintainer.move_files()

        audio_events = maintainer.validate_and_move_segment.call_args.args[5]
        self.assertEqual(
            [event.start_time for event in audio_events],
            [cache_start.timestamp() - 5],
        )


class TestRecordingCleanupAudioEventRetention(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        models = [Event, Previews, Recordings, ReviewSegment, UserReviewStatus]
        self.db.bind(models)
        self.db.create_tables(models)

    def tearDown(self):
        self.db.close()

    def _build_cleanup(self, audio_events: dict) -> RecordingCleanup:
        config = _config(
            record={
                "enabled": True,
                "continuous": {"days": 0},
                "motion": {"days": 0},
                "audio_events": audio_events,
            }
        )
        return RecordingCleanup(config, MagicMock())

    def _insert_recording(self, id: str, age_hours: float) -> None:
        end_time = (
            datetime.datetime.now() - datetime.timedelta(hours=age_hours)
        ).timestamp()
        Recordings.create(
            id=id,
            camera="front_door",
            path=f"/media/frigate/recordings/{id}.mp4",
            start_time=end_time - 10,
            end_time=end_time,
            duration=10,
            motion=0,
            objects=0,
            dBFS=0,
            segment_size=0,
            stream_type="main",
        )

    def _insert_audio_event(self, id: str, age_hours: float) -> None:
        end_time = (
            datetime.datetime.now() - datetime.timedelta(hours=age_hours)
        ).timestamp()
        Event.create(
            id=id,
            label="speech",
            camera="front_door",
            start_time=end_time - 10,
            end_time=end_time,
            top_score=0.8,
            score=0.8,
            false_positive=False,
            zones=[],
            thumbnail="",
            has_clip=True,
            has_snapshot=False,
            region=[],
            box=[],
            area=0,
            plus_id="",
            model_hash="",
            detector_type="cpu",
            model_type="ssd",
            data={"type": "audio"},
        )

    def test_enabled_policy_keeps_overlapping_audio_recording(self):
        cleanup = self._build_cleanup({"enabled": True, "days": 10})
        self._insert_recording("recording", age_hours=1)
        self._insert_audio_event("audio", age_hours=1)

        cleanup.expire_recordings()

        assert Recordings.get_or_none(Recordings.id == "recording") is not None

    def test_disabled_policy_cleans_audio_only_recording(self):
        cleanup = self._build_cleanup({"enabled": False, "days": 10})
        self._insert_recording("recording", age_hours=1)
        self._insert_audio_event("audio", age_hours=1)

        cleanup.expire_recordings()

        assert Recordings.get_or_none(Recordings.id == "recording") is None

    def test_expired_audio_event_does_not_keep_recording(self):
        cleanup = self._build_cleanup({"enabled": True, "days": 10})
        self._insert_recording("recording", age_hours=24 * 11)
        self._insert_audio_event("audio", age_hours=24 * 11)

        cleanup.expire_recordings()

        assert Recordings.get_or_none(Recordings.id == "recording") is None


class TestEventCleanupAudioRetention(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        models = [Event, ReviewSegment]
        self.db.bind(models)
        self.db.create_tables(models)

    def tearDown(self):
        self.db.close()

    def test_audio_event_clip_lifetime_follows_audio_retention(self):
        config = _config(
            record={
                "enabled": True,
                "alerts": {"retain": {"days": 10}},
                "detections": {"retain": {"days": 10}},
                "audio_events": {"enabled": True, "days": 30},
            }
        )
        cleanup = EventCleanup(config, MagicMock(), MagicMock())
        end_time = (datetime.datetime.now() - datetime.timedelta(days=20)).timestamp()
        Event.create(
            id="audio-event",
            label="speech",
            camera="front_door",
            start_time=end_time - 10,
            end_time=end_time,
            top_score=0.8,
            score=0.8,
            false_positive=False,
            zones=[],
            thumbnail="",
            has_clip=True,
            has_snapshot=False,
            region=[],
            box=[],
            area=0,
            plus_id="",
            model_hash="",
            detector_type="cpu",
            model_type="ssd",
            data={"type": "audio"},
        )

        expired = cleanup.expire_clips()

        assert "audio-event" not in expired
        assert Event.get(Event.id == "audio-event").has_clip is True


if __name__ == "__main__":
    unittest.main()
