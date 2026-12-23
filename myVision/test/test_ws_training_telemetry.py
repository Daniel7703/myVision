"""Tests for the admin-only classification of training telemetry broadcasts."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from typing import Any

from myVision.comms.ws import (
    _classify_outbound,
    _collect_zone_names,
    _materialize_for_ws,
)
from myVision.config import FrigateConfig

TOPIC = "detection_training_telemetry"


def _build_config() -> FrigateConfig:
    return FrigateConfig(
        mqtt={"host": "mqtt"},
        auth={"roles": {"house_only": ["front_door"]}},
        cameras={
            "front_door": {
                "ffmpeg": {
                    "inputs": [{"path": "rtsp://10.0.0.1:554/v", "roles": ["detect"]}]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            },
            "garage": {
                "ffmpeg": {
                    "inputs": [{"path": "rtsp://10.0.0.2:554/v", "roles": ["detect"]}]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            },
        },
    )


def _ws(role: str | None) -> Any:
    environ = {} if role is None else {"HTTP_REMOTE_ROLE": role}
    return SimpleNamespace(environ=environ)


class TestTrainingTelemetryTopic(unittest.TestCase):
    def setUp(self) -> None:
        self.config = _build_config()
        self.all_cameras = set(self.config.cameras.keys())
        self.all_zones = _collect_zone_names(self.config)

    def deliver(self, ws: Any, topic: str, payload: Any) -> str | None:
        scope = _classify_outbound(topic, self.all_cameras, self.all_zones)
        message = json.dumps({"topic": topic, "payload": payload})

        return _materialize_for_ws(ws, topic, message, scope, None, self.config)

    def test_topic_is_classified_as_admin_only(self):
        self.assertEqual(
            _classify_outbound(TOPIC, self.all_cameras, self.all_zones),
            ("admin_only", None),
        )

    def test_admin_connection_receives_telemetry(self):
        payload = json.dumps({"job_id": "abc", "sequence": 1, "type": "progress"})

        self.assertIsNotNone(self.deliver(_ws("admin"), TOPIC, payload))

    def test_admin_connection_with_several_roles_receives_telemetry(self):
        payload = json.dumps({"job_id": "abc", "sequence": 1, "type": "progress"})

        self.assertIsNotNone(self.deliver(_ws("house_only,admin"), TOPIC, payload))

    def test_viewer_connection_never_receives_telemetry(self):
        payload = json.dumps({"job_id": "abc", "sequence": 1, "type": "progress"})

        self.assertIsNone(self.deliver(_ws("viewer"), TOPIC, payload))

    def test_restricted_role_never_receives_telemetry(self):
        payload = json.dumps({"job_id": "abc", "sequence": 1, "type": "progress"})

        self.assertIsNone(self.deliver(_ws("house_only"), TOPIC, payload))

    def test_connection_without_a_role_never_receives_telemetry(self):
        payload = json.dumps({"job_id": "abc", "sequence": 1, "type": "progress"})

        self.assertIsNone(self.deliver(_ws(None), TOPIC, payload))

    def test_unknown_role_never_receives_telemetry(self):
        payload = json.dumps({"job_id": "abc", "sequence": 1, "type": "progress"})

        self.assertIsNone(self.deliver(_ws("ghost"), TOPIC, payload))

    def test_unregistered_training_topic_is_dropped_for_everyone(self):
        payload = json.dumps({"job_id": "abc", "sequence": 1, "type": "progress"})

        self.assertEqual(
            _classify_outbound(
                "detection_training_telemetry_v2", self.all_cameras, self.all_zones
            ),
            ("drop", None),
        )
        self.assertIsNone(
            self.deliver(_ws("admin"), "detection_training_telemetry_v2", payload)
        )
        self.assertIsNone(
            self.deliver(_ws("admin"), "detection_training_events", payload)
        )

    def test_global_topics_still_reach_every_connection(self):
        for role in ("admin", "viewer", "house_only", None):
            with self.subTest(role=role):
                self.assertIsNotNone(self.deliver(_ws(role), "model_state", "{}"))


if __name__ == "__main__":
    unittest.main()
