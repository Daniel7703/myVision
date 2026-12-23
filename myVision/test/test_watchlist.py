"""Tests for tracked target matching."""

import datetime
import unittest
from types import SimpleNamespace

from peewee import SqliteDatabase

from myVision.models import TrackedTarget, TrackedTargetHit
from myVision.watchlist.matcher import TrackedTargetMatcher


class TestTrackedTargetMatcher(unittest.TestCase):
    def setUp(self) -> None:
        self.db = SqliteDatabase(":memory:")
        self.db.bind([TrackedTarget, TrackedTargetHit])
        self.db.connect()
        self.db.create_tables([TrackedTarget, TrackedTargetHit])
        self.config = SimpleNamespace(lpr=SimpleNamespace(match_distance=1))
        self.published: list[tuple[str, dict, bool]] = []
        self.detections: list[dict] = []
        self.matcher = TrackedTargetMatcher(
            self.config,
            publish=lambda topic, payload, retain: self.published.append(
                (topic, payload, retain)
            ),
            publish_detection=self.detections.append,
        )

    def tearDown(self) -> None:
        self.db.drop_tables([TrackedTarget, TrackedTargetHit])
        self.db.close()

    def _target(self, target_id: str, kind: str, **kwargs) -> TrackedTarget:
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        return TrackedTarget.create(
            id=target_id,
            name=kwargs.pop("name", target_id),
            kind=kind,
            enabled=kwargs.pop("enabled", True),
            cameras=kwargs.pop("cameras", []),
            face_name=kwargs.pop("face_name", None),
            plate_pattern=kwargs.pop("plate_pattern", None),
            match_mode=kwargs.pop("match_mode", "exact"),
            match_distance=kwargs.pop("match_distance", None),
            cooldown=kwargs.pop("cooldown", 60),
            notify=kwargs.pop("notify", True),
            created_at=now,
            updated_at=now,
        )

    def _face_update(self, name: str, camera: str = "front", **kwargs) -> dict:
        return {
            "type": "face",
            "name": name,
            "camera": camera,
            "id": kwargs.pop("id", "object-1"),
            "score": 0.9,
            "timestamp": 1700000000.0,
            **kwargs,
        }

    def _plate_update(self, plate: str, camera: str = "front", **kwargs) -> dict:
        return {
            "type": "lpr",
            "plate": plate,
            "camera": camera,
            "id": kwargs.pop("id", "object-1"),
            "score": 0.9,
            "timestamp": 1700000000.0,
            **kwargs,
        }

    def test_face_hit_records_and_notifies(self) -> None:
        self._target("t1", "face", face_name="Alice")

        self.matcher.handle_tracked_object_update(self._face_update("Alice"))

        self.assertEqual(TrackedTargetHit.select().count(), 1)
        self.assertEqual(len(self.published), 1)
        self.assertEqual(self.published[0][0], "watchlist_hit")
        self.assertEqual(self.published[0][1]["target_name"], "t1")
        self.assertEqual(len(self.detections), 1)
        self.assertEqual(self.detections[0]["kind"], "face")

    def test_face_mismatch_is_ignored(self) -> None:
        self._target("t1", "face", face_name="Alice")

        self.matcher.handle_tracked_object_update(self._face_update("Bob"))

        self.assertEqual(TrackedTargetHit.select().count(), 0)
        self.assertEqual(self.published, [])

    def test_plate_exact_hit(self) -> None:
        self._target("t1", "plate", plate_pattern="ABC123")

        self.matcher.handle_tracked_object_update(self._plate_update("ABC123"))

        self.assertEqual(TrackedTargetHit.select().count(), 1)

    def test_plate_exact_mismatch_is_ignored(self) -> None:
        self._target("t1", "plate", plate_pattern="ABC123")

        self.matcher.handle_tracked_object_update(self._plate_update("ABD123"))

        self.assertEqual(TrackedTargetHit.select().count(), 0)

    def test_plate_fuzzy_hit_uses_default_distance(self) -> None:
        self._target("t1", "plate", plate_pattern="ABC123", match_mode="fuzzy")

        self.matcher.handle_tracked_object_update(self._plate_update("ABD123"))

        self.assertEqual(TrackedTargetHit.select().count(), 1)

    def test_plate_fuzzy_hit_respects_target_distance(self) -> None:
        self._target(
            "t1",
            "plate",
            plate_pattern="ABC123",
            match_mode="fuzzy",
            match_distance=0,
        )

        self.matcher.handle_tracked_object_update(self._plate_update("ABD123"))

        self.assertEqual(TrackedTargetHit.select().count(), 0)

    def test_same_object_only_hits_once(self) -> None:
        self._target("t1", "face", face_name="Alice")

        self.matcher.handle_tracked_object_update(self._face_update("Alice"))
        self.matcher.handle_tracked_object_update(self._face_update("Alice"))

        self.assertEqual(TrackedTargetHit.select().count(), 1)
        self.assertEqual(len(self.published), 1)

    def test_cooldown_suppresses_second_notification(self) -> None:
        self._target("t1", "face", face_name="Alice")

        self.matcher.handle_tracked_object_update(
            self._face_update("Alice", id="object-1")
        )
        self.matcher.handle_tracked_object_update(
            self._face_update("Alice", id="object-2")
        )

        self.assertEqual(TrackedTargetHit.select().count(), 2)
        self.assertEqual(len(self.published), 1)

    def test_different_cameras_notify_separately(self) -> None:
        self._target("t1", "face", face_name="Alice")

        self.matcher.handle_tracked_object_update(
            self._face_update("Alice", camera="front", id="object-1")
        )
        self.matcher.handle_tracked_object_update(
            self._face_update("Alice", camera="back", id="object-2")
        )

        self.assertEqual(TrackedTargetHit.select().count(), 2)
        self.assertEqual(len(self.published), 2)

    def test_camera_scope_is_respected(self) -> None:
        self._target("t1", "face", face_name="Alice", cameras=["back"])

        self.matcher.handle_tracked_object_update(
            self._face_update("Alice", camera="front")
        )

        self.assertEqual(TrackedTargetHit.select().count(), 0)

    def test_disabled_target_is_not_matched(self) -> None:
        self._target("t1", "face", face_name="Alice", enabled=False)

        self.matcher.handle_tracked_object_update(self._face_update("Alice"))

        self.assertEqual(TrackedTargetHit.select().count(), 0)
        self.assertEqual(self.published, [])

    def test_notify_false_still_records_hit(self) -> None:
        self._target("t1", "face", face_name="Alice", notify=False)

        self.matcher.handle_tracked_object_update(self._face_update("Alice"))

        self.assertEqual(TrackedTargetHit.select().count(), 1)
        self.assertEqual(self.published, [])
        self.assertEqual(len(self.detections), 1)


if __name__ == "__main__":
    unittest.main()
