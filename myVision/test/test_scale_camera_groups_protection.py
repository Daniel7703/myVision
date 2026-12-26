"""Protection tests ensuring camera_groups stays display-only."""

import unittest
from copy import deepcopy
from typing import Any

from myVision.config import FrigateConfig
from myVision.models import User
from myVision.scale.config_policy import resolve_camera_policies
from myVision.scale.config_state import ConfigState
from myVision.scale.policy import ResolvedPolicy
from myVision.scale.scheduler import (
    CameraDemand,
    FirstFitNodeScheduler,
    NodeCandidate,
    NodeCapacity,
    NodeUsage,
    PlacementDecision,
)


def _base_config() -> dict[str, Any]:
    return {
        "mqtt": {"host": "mqtt"},
        "semantic_search": {"enabled": True},
        "sites": {
            "site-a": {
                "semantic_search": {"enabled": True},
                "retention_policy": {"template": "30d"},
                "capacity_budget": {"max_cameras": 10},
            },
            "site-b": {
                "semantic_search": {"enabled": False},
                "retention_policy": {"template": "180d"},
            },
        },
        "edge_nodes": {
            "edge-a": {
                "site": "site-a",
                "capabilities": ["gpu", "npu"],
                "capacity_budget": {
                    "max_cameras": 8,
                    "max_event_rate": 1000,
                    "max_embedding_rate": 100,
                    "max_storage_bytes": 10**12,
                    "max_accelerator_slots": 2,
                    "reserved_ratio": 0.25,
                },
            },
            "edge-b": {
                "site": "site-b",
                "capabilities": ["cpu"],
                "capacity_budget": {
                    "max_cameras": 4,
                    "max_event_rate": 500,
                    "max_embedding_rate": 50,
                    "max_storage_bytes": 10**11,
                    "max_accelerator_slots": 1,
                },
            },
        },
        "cameras": {
            "cam-a": {
                "site": "site-a",
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            },
            "cam-b": {
                "site": "site-b",
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            },
        },
    }


def _with_groups() -> dict[str, Any]:
    data = deepcopy(_base_config())
    data["camera_groups"] = {
        "parking": {
            "cameras": ["cam-b", "cam-a"],
            "icon": "car",
            "order": 2,
        },
        "entrance": {
            "cameras": ["cam-a"],
            "icon": "door",
            "order": 1,
        },
    }
    return data


def _schedule_camera(config: FrigateConfig, camera_id: str) -> PlacementDecision:
    camera = config.cameras[camera_id]
    assert camera.site is not None
    candidates: list[NodeCandidate] = []
    for node_id, node in config.edge_nodes.items():
        if node.site != camera.site:
            continue
        budget = node.capacity_budget
        if budget is None:
            continue
        candidates.append(
            NodeCandidate(
                node_id=node_id,
                site_id=node.site,
                capabilities=frozenset(node.capabilities),
                capacity=NodeCapacity(
                    max_cameras=budget.max_cameras or 100,
                    max_event_rate=budget.max_event_rate or 1000.0,
                    max_embedding_rate=budget.max_embedding_rate or 100.0,
                    max_storage_bytes=budget.max_storage_bytes or 10**12,
                    max_accelerator_slots=budget.max_accelerator_slots or 0,
                    reserved_ratio=budget.reserved_ratio,
                ),
                usage=NodeUsage(),
            )
        )
    demand = CameraDemand(camera_id=camera_id, site_id=camera.site)
    return FirstFitNodeScheduler().select_node(demand, candidates)


def _policies(config: FrigateConfig, camera_id: str) -> dict[str, ResolvedPolicy[Any]]:
    return resolve_camera_policies(config, camera_id)


class TestCameraGroupsProtection(unittest.TestCase):
    def test_camera_groups_do_not_change_scheduling(self) -> None:
        base = FrigateConfig(**deepcopy(_base_config()))
        grouped = FrigateConfig(**_with_groups())

        for camera_id in ("cam-a", "cam-b"):
            with self.subTest(camera_id=camera_id):
                self.assertEqual(
                    _schedule_camera(base, camera_id),
                    _schedule_camera(grouped, camera_id),
                )
        self.assertNotIn("camera_groups", CameraDemand.__dataclass_fields__)
        self.assertNotIn("camera_groups", NodeCandidate.__dataclass_fields__)

    def test_camera_groups_do_not_change_permission_scope(self) -> None:
        base = FrigateConfig(**deepcopy(_base_config()))
        grouped = FrigateConfig(**_with_groups())
        roles = {"viewer": ["cam-a"]}

        for config in (base, grouped):
            self.assertEqual(
                User.get_allowed_cameras("viewer", roles, set(config.cameras)),
                ["cam-a"],
            )
            self.assertEqual(
                set(config.cameras),
                {"cam-a", "cam-b"},
            )

    def test_camera_groups_do_not_change_retention_or_search_policy(self) -> None:
        base = FrigateConfig(**deepcopy(_base_config()))
        grouped = FrigateConfig(**_with_groups())

        for camera_id in ("cam-a", "cam-b"):
            with self.subTest(camera_id=camera_id):
                before = _policies(base, camera_id)
                after = _policies(grouped, camera_id)
                self.assertEqual(before, after)

    def test_camera_groups_do_not_change_semantic_search_scope(self) -> None:
        base = FrigateConfig(**deepcopy(_base_config()))
        grouped = FrigateConfig(**_with_groups())

        def search_scope(config: FrigateConfig) -> set[str]:
            return {
                camera_id
                for camera_id in config.cameras
                if resolve_camera_policies(config, camera_id)[
                    "semantic_search_enabled"
                ].value
            }

        self.assertEqual(search_scope(base), {"cam-a"})
        self.assertEqual(search_scope(grouped), {"cam-a"})

    def test_camera_groups_do_not_change_desired_state_scope_or_policies(self) -> None:
        base = FrigateConfig(**deepcopy(_base_config()))
        grouped = FrigateConfig(**_with_groups())

        def node_scope(state: ConfigState) -> dict[str, Any]:
            desired = state.render_desired_state("edge-a")
            cameras = desired["cameras"]
            assert isinstance(cameras, list)
            return {
                "site_id": desired["site_id"],
                "camera_ids": [item["camera_id"] for item in cameras],
                "policies": {item["camera_id"]: item["policies"] for item in cameras},
            }

        self.assertEqual(
            node_scope(ConfigState(base)),
            node_scope(ConfigState(grouped)),
        )


if __name__ == "__main__":
    unittest.main()
