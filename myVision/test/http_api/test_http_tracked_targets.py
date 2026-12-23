"""Tests for tracked target recognition endpoints and face reference guards."""

import datetime
import os
import shutil
import tempfile
from unittest.mock import Mock, patch

from myVision.api.auth import get_allowed_cameras_for_filter
from myVision.models import Event, TrackedTarget, TrackedTargetHit
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpTrackedTargetRecognition(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, TrackedTarget, TrackedTargetHit])
        self.db.create_tables([TrackedTarget, TrackedTargetHit], safe=True)
        self.app = super().create_app()

        self.root = tempfile.mkdtemp()
        self.face_dir = os.path.join(self.root, "faces")
        os.makedirs(self.face_dir)

        face_patch = patch("myVision.api.classification.FACE_DIR", self.face_dir)
        face_patch.start()
        self.addCleanup(face_patch.stop)

        self.embeddings = Mock()
        self.app.embeddings = self.embeddings

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _insert_target(self, kind: str, name: str, **kwargs) -> TrackedTarget:
        now = datetime.datetime.now(datetime.UTC).timestamp()
        defaults = {
            "id": f"target-{name}",
            "name": name,
            "kind": kind,
            "enabled": True,
            "cameras": [],
            "cooldown": 60,
            "notify": True,
            "created_at": now,
            "updated_at": now,
        }
        defaults.update(kwargs)
        return TrackedTarget.insert(**defaults).execute()

    def test_recognize_plate_returns_match(self):
        self.app.frigate_config.lpr.enabled = True
        self.embeddings.recognize_plate.return_value = {
            "success": True,
            "plate": "ABC123",
            "confidence": 0.93,
        }

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/lpr/recognize_plate",
                files={"file": ("crop.jpg", b"fake-image", "image/jpeg")},
                params={"camera": "front_door"},
            )

        assert response.status_code == 200
        assert response.json()["plate"] == "ABC123"
        assert response.json()["confidence"] == 0.93
        self.embeddings.recognize_plate.assert_called_once_with(
            b"fake-image", "front_door"
        )

    def test_recognize_plate_forwards_source_dimensions(self):
        self.app.frigate_config.lpr.enabled = True
        self.embeddings.recognize_plate.return_value = {
            "success": True,
            "plate": "ABC123",
            "confidence": 0.93,
        }

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/lpr/recognize_plate",
                files={"file": ("crop.jpg", b"fake-image", "image/jpeg")},
                params={
                    "camera": "front_door",
                    "source_width": 1920,
                    "source_height": 1080,
                },
            )

        assert response.status_code == 200
        self.embeddings.recognize_plate.assert_called_once_with(
            b"fake-image",
            "front_door",
            source_width=1920,
            source_height=1080,
        )

    def test_recognize_plate_ignores_invalid_source_dimensions(self):
        self.app.frigate_config.lpr.enabled = True
        self.embeddings.recognize_plate.return_value = {
            "success": True,
            "plate": "ABC123",
            "confidence": 0.93,
        }

        cases = [
            ("source_width", 0, "source_height", 1080),
            ("source_width", -1, "source_height", 1080),
            ("source_height", 0, "source_width", 1920),
            ("source_height", 20000, "source_width", 1920),
        ]

        for invalid_field, invalid_value, valid_field, valid_value in cases:
            with self.subTest(field=invalid_field, value=invalid_value):
                self.embeddings.recognize_plate.reset_mock()
                params = {
                    "camera": "front_door",
                    invalid_field: invalid_value,
                    valid_field: valid_value,
                }

                with (
                    self.assertLogs(
                        "myVision.api.classification", level="WARNING"
                    ) as logs,
                    AuthTestClient(self.app) as client,
                ):
                    response = client.post(
                        "/lpr/recognize_plate",
                        files={"file": ("crop.jpg", b"fake-image", "image/jpeg")},
                        params=params,
                    )

                assert response.status_code == 200
                assert any(
                    f"Ignoring invalid manual LPR {invalid_field}" in line
                    for line in logs.output
                )
                self.embeddings.recognize_plate.assert_called_once_with(
                    b"fake-image",
                    "front_door",
                    **{valid_field: valid_value},
                )

    def test_recognize_plate_disabled(self):
        self.app.frigate_config.lpr.enabled = False

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/lpr/recognize_plate",
                files={"file": ("crop.jpg", b"fake-image", "image/jpeg")},
            )

        assert response.status_code == 400
        assert "not enabled" in response.json()["message"].lower()
        self.embeddings.recognize_plate.assert_not_called()

    def test_recognize_plate_without_detection(self):
        self.app.frigate_config.lpr.enabled = True
        self.embeddings.recognize_plate.return_value = {
            "success": False,
            "message": "No license plate detected in the selected region.",
        }

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/lpr/recognize_plate",
                files={"file": ("crop.jpg", b"fake-image", "image/jpeg")},
            )

        assert response.status_code == 400
        assert response.json()["success"] is False

    def test_delete_referenced_face_collection_is_blocked(self):
        self.app.frigate_config.face_recognition.enabled = True
        self._insert_target("face", "Alice", face_name="Alice")
        os.makedirs(os.path.join(self.face_dir, "Alice"))
        face_file = os.path.join(self.face_dir, "Alice", "1.webp")

        with open(face_file, "w") as f:
            f.write("face")

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/faces/Alice/delete",
                json={"ids": ["1.webp"]},
            )

        assert response.status_code == 409
        assert "tracked target" in response.json()["message"].lower()
        assert os.path.exists(face_file)
        self.embeddings.delete_face_ids.assert_not_called()

    def test_delete_partial_face_collection_is_allowed(self):
        self.app.frigate_config.face_recognition.enabled = True
        self._insert_target("face", "Alice", face_name="Alice")
        os.makedirs(os.path.join(self.face_dir, "Alice"))

        for image_id in ("1.webp", "2.webp"):
            with open(os.path.join(self.face_dir, "Alice", image_id), "w") as f:
                f.write("face")

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/faces/Alice/delete",
                json={"ids": ["1.webp"]},
            )

        assert response.status_code == 200
        self.embeddings.delete_face_ids.assert_called_once_with("Alice", ["1.webp"])

    def test_delete_unreferenced_face_collection_is_allowed(self):
        self.app.frigate_config.face_recognition.enabled = True
        os.makedirs(os.path.join(self.face_dir, "Bob"))

        with open(os.path.join(self.face_dir, "Bob", "1.webp"), "w") as f:
            f.write("face")

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/faces/Bob/delete",
                json={"ids": ["1.webp"]},
            )

        assert response.status_code == 200
        self.embeddings.delete_face_ids.assert_called_once_with("Bob", ["1.webp"])

    def test_rename_referenced_face_collection_is_blocked(self):
        self.app.frigate_config.face_recognition.enabled = True
        self._insert_target("face", "Alice", face_name="Alice")

        with AuthTestClient(self.app) as client:
            response = client.put(
                "/faces/Alice/rename",
                json={"new_name": "Alicia"},
            )

        assert response.status_code == 409
        assert "tracked target" in response.json()["message"].lower()
        self.embeddings.rename_face.assert_not_called()

    def test_rename_unreferenced_face_collection_is_allowed(self):
        self.app.frigate_config.face_recognition.enabled = True

        with AuthTestClient(self.app) as client:
            response = client.put(
                "/faces/Bob/rename",
                json={"new_name": "Robert"},
            )

        assert response.status_code == 200
        self.embeddings.rename_face.assert_called_once_with("Bob", "Robert")


class TestHttpTrackedTargetsApi(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, TrackedTarget, TrackedTargetHit])
        self.db.create_tables([TrackedTarget, TrackedTargetHit], safe=True)
        self.app = super().create_app()

        self.root = tempfile.mkdtemp()
        self.face_dir = os.path.join(self.root, "faces")
        os.makedirs(self.face_dir)

        face_patch = patch("myVision.api.tracked_targets.FACE_DIR", self.face_dir)
        face_patch.start()
        self.addCleanup(face_patch.stop)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _now(self) -> float:
        return datetime.datetime.now(datetime.UTC).timestamp()

    def _insert_target(self, kind: str, name: str, **kwargs) -> TrackedTarget:
        now = self._now()
        defaults = {
            "id": f"target-{name}",
            "name": name,
            "kind": kind,
            "enabled": True,
            "cameras": [],
            "cooldown": 60,
            "notify": True,
            "created_at": now,
            "updated_at": now,
        }
        defaults.update(kwargs)
        return TrackedTarget.insert(**defaults).execute()

    def _create_face(self, name: str) -> None:
        os.makedirs(os.path.join(self.face_dir, name), exist_ok=True)

    def test_create_face_target(self):
        self._create_face("Alice")

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/tracked_targets",
                json={
                    "name": "Alice at the door",
                    "kind": "face",
                    "face_name": "Alice",
                    "cameras": ["front_door"],
                    "notes": "neighbor",
                },
            )

        assert response.status_code == 201
        body = response.json()
        assert body["name"] == "Alice at the door"
        assert body["face_name"] == "Alice"
        assert body["plate_pattern"] is None
        assert body["cameras"] == ["front_door"]
        assert body["cooldown"] == 60
        assert TrackedTarget.select().count() == 1

    def test_create_plate_target(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/tracked_targets",
                json={
                    "name": "Delivery van",
                    "kind": "plate",
                    "plate_pattern": "ABC123",
                    "match_mode": "fuzzy",
                    "match_distance": 1,
                },
            )

        assert response.status_code == 201
        body = response.json()
        assert body["kind"] == "plate"
        assert body["plate_pattern"] == "ABC123"
        assert body["match_mode"] == "fuzzy"
        assert body["match_distance"] == 1
        assert body["face_name"] is None

    def test_create_face_target_requires_existing_face(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/tracked_targets",
                json={"name": "Ghost", "kind": "face", "face_name": "Nobody"},
            )

        assert response.status_code == 400
        assert "does not exist" in response.json()["detail"]
        assert TrackedTarget.select().count() == 0

    def test_create_face_target_rejects_unknown_name(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/tracked_targets",
                json={"name": "Unknown", "kind": "face", "face_name": "unknown"},
            )

        assert response.status_code == 400
        assert "reserved" in response.json()["detail"]
        assert TrackedTarget.select().count() == 0

    def test_create_target_with_unknown_camera(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/tracked_targets",
                json={
                    "name": "Bad camera",
                    "kind": "plate",
                    "plate_pattern": "ABC123",
                    "cameras": ["nowhere"],
                },
            )

        assert response.status_code == 400
        assert "Unknown cameras" in response.json()["detail"]

    def test_viewer_cannot_create_target(self):
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/tracked_targets",
                json={"name": "Blocked", "kind": "plate", "plate_pattern": "ABC123"},
                headers={"remote-role": "viewer"},
            )

        assert response.status_code == 403
        assert TrackedTarget.select().count() == 0

    def test_list_filters_enabled_and_kind(self):
        self._insert_target("face", "Alice", face_name="Alice")
        self._insert_target("plate", "Van", plate_pattern="ABC123")
        self._insert_target("plate", "Old", plate_pattern="XYZ", enabled=False)

        with AuthTestClient(self.app) as client:
            all_targets = client.get("/tracked_targets")
            plates = client.get("/tracked_targets", params={"kind": "plate"})
            enabled = client.get("/tracked_targets", params={"enabled": True})

        assert all_targets.status_code == 200
        assert len(all_targets.json()) == 3
        assert [t["name"] for t in plates.json()] == ["Old", "Van"]
        assert len(enabled.json()) == 2

    def test_update_target(self):
        self._insert_target("face", "Alice", face_name="Alice")

        with AuthTestClient(self.app) as client:
            response = client.put(
                "/tracked_targets/target-Alice",
                json={
                    "name": "Alice updated",
                    "cooldown": 90,
                    "notify": False,
                    "notes": "updated",
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "Alice updated"
        assert body["cooldown"] == 90
        assert body["notify"] is False
        assert body["face_name"] == "Alice"

        stored = TrackedTarget.get(TrackedTarget.id == "target-Alice")
        assert stored.cooldown == 90
        assert stored.notify is False

    def test_delete_target_removes_hits(self):
        self._insert_target("plate", "Van", plate_pattern="ABC123")
        TrackedTargetHit.insert(
            id="hit-1",
            target_id="target-Van",
            camera="front_door",
            kind="plate",
            value="ABC123",
            timestamp=self._now(),
        ).execute()

        with AuthTestClient(self.app) as client:
            response = client.delete("/tracked_targets/target-Van")

        assert response.status_code == 200
        assert response.json()["success"] is True
        assert TrackedTarget.select().count() == 0
        assert TrackedTargetHit.select().count() == 0

    def test_hits_require_camera_access(self):
        self.app.dependency_overrides[get_allowed_cameras_for_filter] = lambda: [
            "front_door"
        ]

        with AuthTestClient(self.app) as client:
            response = client.get(
                "/tracked_targets/hits", params={"camera": "back_yard"}
            )

        assert response.status_code == 403

    def test_hits_filter_by_target(self):
        self._insert_target("plate", "Van", plate_pattern="ABC123")
        self._insert_target("plate", "Car", plate_pattern="XYZ789")
        now = self._now()

        for hit_id, target_id in (("hit-1", "target-Van"), ("hit-2", "target-Car")):
            TrackedTargetHit.insert(
                id=hit_id,
                target_id=target_id,
                camera="front_door",
                kind="plate",
                value="ABC123",
                timestamp=now,
            ).execute()

        with AuthTestClient(self.app) as client:
            response = client.get(
                "/tracked_targets/hits", params={"target_id": "target-Van"}
            )

        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert body["hits"][0]["id"] == "hit-1"
