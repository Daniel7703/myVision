import unittest
from copy import deepcopy

from pydantic import ValidationError

from myVision.config import (
    CapacityAlertThresholdsConfig,
    CapacityBudgetConfig,
    DeploymentConfig,
    DeploymentModeEnum,
    EdgeNodeDeploymentConfig,
    FrigateConfig,
    RetentionAssetCategory,
    RetentionPolicyConfig,
    RetentionTemplateEnum,
)


class TestScaleConfig(unittest.TestCase):
    def setUp(self) -> None:
        self.minimal = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "back": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {
                        "height": 1080,
                        "width": 1920,
                        "fps": 5,
                    },
                }
            },
        }

    def test_legacy_config_defaults_are_preserved(self) -> None:
        config = FrigateConfig(**deepcopy(self.minimal))

        self.assertFalse(config.semantic_search.enabled)
        self.assertFalse(config.record.enabled)
        self.assertEqual(config.record.continuous.days, 0)
        self.assertEqual(config.record.motion.days, 0)
        self.assertEqual(config.camera_groups, {})
        self.assertEqual(config.sites, {})
        self.assertEqual(config.edge_nodes, {})

        camera = config.cameras["back"]
        self.assertIsNone(camera.site)
        self.assertIsNone(camera.semantic_search.enabled)
        self.assertIsNone(camera.retention_policy)
        self.assertIsNone(camera.capacity_budget)

        self.assertEqual(config.deployment.mode, DeploymentModeEnum.all_in_one)
        self.assertIsNone(config.deployment.node_id)
        self.assertIsNone(config.deployment.control_plane_url)
        self.assertEqual(
            config.retention_policy.template,
            RetentionTemplateEnum.government_90,
        )
        self.assertEqual(config.retention_policy.resolved_days(), 90)
        self.assertIsNone(config.retention_policy.retention_days)
        self.assertEqual(config.capacity_budget.reserved_ratio, 0.3)
        self.assertIsNone(config.capacity_budget.max_cameras)
        self.assertIsNone(config.capacity_budget.max_event_rate)
        self.assertIsNone(config.capacity_budget.max_embedding_rate)
        self.assertIsNone(config.capacity_budget.max_storage_bytes)
        self.assertIsNone(config.capacity_budget.max_accelerator_slots)

    def test_new_topology_and_policy_fields_parse(self) -> None:
        data = deepcopy(self.minimal)
        data.update(
            {
                "deployment": {
                    "mode": "edge-agent",
                    "node_id": "edge-1",
                    "control_plane_url": "https://control.example.com",
                },
                "semantic_search": {"enabled": True},
                "retention_policy": {"template": "180d"},
                "capacity_budget": {"max_event_rate": 2000.0},
                "sites": {
                    "site-a": {
                        "name": "Site A",
                        "semantic_search": {"enabled": True},
                        "retention_policy": {"template": "30d"},
                        "capacity_budget": {
                            "max_cameras": 120,
                            "reserved_ratio": 0.25,
                        },
                    }
                },
                "edge_nodes": {
                    "edge-1": {
                        "site": "site-a",
                        "capabilities": ["gpu", "npu"],
                        "capacity_budget": {
                            "max_cameras": 60,
                            "max_event_rate": 500.0,
                            "max_embedding_rate": 100.0,
                            "max_storage_bytes": 1000000000000,
                            "max_accelerator_slots": 4,
                        },
                    }
                },
            }
        )
        data["cameras"]["back"].update(
            {
                "site": "site-a",
                "semantic_search": {"enabled": False},
                "retention_policy": {
                    "template": "custom",
                    "retention_days": 45,
                },
                "capacity_budget": {
                    "max_cameras": 5,
                    "reserved_ratio": 0.1,
                },
            }
        )

        config = FrigateConfig(**data)

        self.assertEqual(config.deployment.mode, DeploymentModeEnum.edge_agent)
        self.assertEqual(config.deployment.node_id, "edge-1")
        self.assertEqual(
            config.deployment.control_plane_url, "https://control.example.com"
        )
        self.assertEqual(config.sites["site-a"].name, "Site A")
        self.assertTrue(config.sites["site-a"].semantic_search.enabled)
        self.assertEqual(
            config.sites["site-a"].retention_policy.template,
            RetentionTemplateEnum.standard_30,
        )
        self.assertEqual(config.sites["site-a"].capacity_budget.max_cameras, 120)
        self.assertEqual(config.sites["site-a"].capacity_budget.reserved_ratio, 0.25)
        self.assertEqual(config.edge_nodes["edge-1"].site, "site-a")
        self.assertEqual(config.edge_nodes["edge-1"].capabilities, ["gpu", "npu"])
        self.assertEqual(config.edge_nodes["edge-1"].capacity_budget.max_cameras, 60)
        self.assertEqual(
            config.edge_nodes["edge-1"].capacity_budget.max_storage_bytes,
            1000000000000,
        )
        self.assertEqual(config.retention_policy.resolved_days(), 180)
        self.assertEqual(config.capacity_budget.max_event_rate, 2000.0)

        camera = config.cameras["back"]
        self.assertEqual(camera.site, "site-a")
        self.assertIs(camera.semantic_search.enabled, False)
        self.assertEqual(camera.retention_policy.template, RetentionTemplateEnum.custom)
        self.assertEqual(camera.retention_policy.resolved_days(), 45)
        self.assertEqual(camera.capacity_budget.max_cameras, 5)
        self.assertEqual(camera.capacity_budget.reserved_ratio, 0.1)

    def test_camera_and_edge_node_site_references_are_validated(self) -> None:
        data = deepcopy(self.minimal)
        data["cameras"]["back"]["site"] = "missing"
        with self.assertRaisesRegex(ValidationError, "references site 'missing'"):
            FrigateConfig(**data)

        data = deepcopy(self.minimal)
        data["edge_nodes"] = {"edge-1": {"site": "missing"}}
        with self.assertRaisesRegex(
            ValidationError, "Edge node 'edge-1' references site 'missing'"
        ):
            FrigateConfig(**data)

    def test_retention_templates_and_custom_validation(self) -> None:
        self.assertEqual(
            RetentionPolicyConfig(
                template=RetentionTemplateEnum.standard_30
            ).resolved_days(),
            30,
        )
        self.assertEqual(
            RetentionPolicyConfig(
                template=RetentionTemplateEnum.government_90
            ).resolved_days(),
            90,
        )
        self.assertEqual(
            RetentionPolicyConfig(
                template=RetentionTemplateEnum.high_sensitivity_180
            ).resolved_days(),
            180,
        )
        custom = RetentionPolicyConfig(
            template=RetentionTemplateEnum.custom, retention_days=45
        )
        self.assertEqual(custom.resolved_days(), 45)
        override = RetentionPolicyConfig(
            template=RetentionTemplateEnum.government_90, retention_days=60
        )
        self.assertEqual(override.resolved_days(), 60)

        with self.assertRaises(ValidationError):
            RetentionPolicyConfig(template=RetentionTemplateEnum.custom)
        with self.assertRaises(ValidationError):
            RetentionPolicyConfig(retention_days=0)

    def test_capacity_and_deployment_validation(self) -> None:
        with self.assertRaises(ValidationError):
            CapacityBudgetConfig(max_cameras=-1)
        with self.assertRaises(ValidationError):
            CapacityBudgetConfig(reserved_ratio=1.0)
        with self.assertRaises(ValidationError):
            DeploymentConfig(mode="invalid")

    def test_edge_node_deployment_config_parses_and_validates(self) -> None:
        defaults = EdgeNodeDeploymentConfig(host=" edge-1.local ")
        self.assertEqual(defaults.host, "edge-1.local")
        self.assertEqual(defaults.ssh_port, 22)
        self.assertEqual(defaults.username, "root")
        self.assertIsNone(defaults.identity_file)
        self.assertIsNone(defaults.password)
        self.assertIsNone(defaults.remote_dir)
        self.assertEqual(defaults.image, "ghcr.io/daniel7703/myvision:stable")
        self.assertIsNone(defaults.control_plane_url)
        self.assertEqual(defaults.media_port, 5002)
        self.assertIsNone(defaults.public_base_url)

        configured = EdgeNodeDeploymentConfig(
            host="192.168.1.50",
            ssh_port=2222,
            username="deploy-user",
            identity_file="/root/.ssh/id_ed25519",
            password="edge-secret",
            remote_dir="/opt/frigate-edge/edge-1/",
            image="ghcr.io/example/frigate:edge",
            control_plane_url="wss://control.example.com/edge/connect",
            media_port=5003,
            public_base_url="https://edge.example.com/media/",
        )
        self.assertEqual(configured.image, "ghcr.io/example/frigate:edge")
        self.assertEqual(configured.password, "edge-secret")
        self.assertEqual(configured.remote_dir, "/opt/frigate-edge/edge-1")
        self.assertEqual(configured.public_base_url, "https://edge.example.com/media")
        self.assertIsNone(EdgeNodeDeploymentConfig(host="edge-1", password="").password)
        legacy = EdgeNodeDeploymentConfig(
            host="edge-1",
            image=" ghcr.io/blakeblackshear/frigate:stable ",
        )
        self.assertEqual(legacy.image, "ghcr.io/daniel7703/myvision:stable")

        data = deepcopy(self.minimal)
        data["edge_nodes"] = {
            "edge-1": {
                "site": None,
                "capabilities": ["gpu"],
                "deployment": {"host": "192.168.1.50"},
            }
        }
        config = FrigateConfig(**data)
        self.assertEqual(config.edge_nodes["edge-1"].deployment.host, "192.168.1.50")

        for payload in (
            {"host": "bad host"},
            {"host": "-bad"},
            {"host": "edge-1", "ssh_port": 0},
            {"host": "edge-1", "ssh_port": 70000},
            {"host": "edge-1", "username": "bad name"},
            {"host": "edge-1", "password": "bad\npassword"},
            {"host": "edge-1", "password": "bad\rpassword"},
            {"host": "edge-1", "password": "bad\x00password"},
            {"host": "edge-1", "remote_dir": "relative/path"},
            {"host": "edge-1", "remote_dir": "/opt/../escape"},
            {"host": "edge-1", "image": "bad image"},
            {"host": "edge-1", "control_plane_url": "ftp://control"},
            {"host": "edge-1", "control_plane_url": "ws://"},
            {"host": "edge-1", "media_port": 0},
            {"host": "edge-1", "public_base_url": "ftp://edge"},
            {"host": "edge-1", "public_base_url": "http://edge?x=1"},
            {"host": "edge-1", "public_base_url": "http://edge#frag"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValidationError):
                    EdgeNodeDeploymentConfig(**payload)

    def test_capacity_alert_thresholds_parse_and_validate(self) -> None:
        default_config = FrigateConfig(**deepcopy(self.minimal))
        for field in (
            "event_rate",
            "capacity_ratio",
            "embedding_latency_ms",
            "retention_warning_days",
        ):
            self.assertIsNone(getattr(default_config.capacity_alert_thresholds, field))

        data = deepcopy(self.minimal)
        data["capacity_alert_thresholds"] = {
            "event_rate": 5.0,
            "capacity_ratio": 0.8,
            "embedding_latency_ms": 250.0,
            "retention_warning_days": 30,
        }
        data["sites"] = {
            "site-a": {
                "capacity_alert_thresholds": {
                    "event_rate": 2.0,
                    "retention_warning_days": 14,
                }
            }
        }
        config = FrigateConfig(**data)
        self.assertEqual(config.capacity_alert_thresholds.event_rate, 5.0)
        self.assertEqual(config.capacity_alert_thresholds.capacity_ratio, 0.8)
        self.assertEqual(config.capacity_alert_thresholds.embedding_latency_ms, 250.0)
        self.assertEqual(config.capacity_alert_thresholds.retention_warning_days, 30)
        site_thresholds = config.sites["site-a"].capacity_alert_thresholds
        self.assertIsNotNone(site_thresholds)
        self.assertEqual(site_thresholds.event_rate, 2.0)
        self.assertEqual(site_thresholds.retention_warning_days, 14)
        self.assertIsNone(site_thresholds.capacity_ratio)

        invalid = [
            {"event_rate": -1},
            {"capacity_ratio": -0.1},
            {"capacity_ratio": 1.1},
            {"embedding_latency_ms": -1},
            {"retention_warning_days": 0},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises(ValidationError):
                    CapacityAlertThresholdsConfig(**payload)

    def test_camera_groups_remain_display_only(self) -> None:
        data = deepcopy(self.minimal)
        data["camera_groups"] = {
            "outside": {"cameras": ["back"], "icon": "LuCar", "order": 0}
        }
        config = FrigateConfig(**data)

        self.assertEqual(config.camera_groups["outside"].cameras, ["back"])
        self.assertEqual(config.sites, {})
        self.assertIsNone(config.cameras["back"].site)

    def test_retention_asset_category_overrides(self) -> None:
        policy = RetentionPolicyConfig(
            template="90d",
            asset_overrides={
                "recordings": 30,
                "event_clips": 45,
                "event_metadata": 90,
                "thumbnails": 14,
                "semantic_vectors": 180,
            },
        )
        resolved = policy.resolved_assets()
        self.assertEqual(resolved[RetentionAssetCategory.recordings], 30)
        self.assertEqual(resolved[RetentionAssetCategory.event_clips], 45)
        self.assertEqual(resolved[RetentionAssetCategory.event_metadata], 90)
        self.assertEqual(resolved[RetentionAssetCategory.thumbnails], 14)
        self.assertEqual(resolved[RetentionAssetCategory.semantic_vectors], 180)
        self.assertEqual(
            policy.resolved_asset_days(RetentionAssetCategory.recordings), 30
        )
        default_policy = RetentionPolicyConfig()
        self.assertEqual(
            default_policy.resolved_asset_days(RetentionAssetCategory.recordings), 90
        )
        with self.assertRaises(ValidationError):
            RetentionPolicyConfig(asset_overrides={"recordings": 0})


if __name__ == "__main__":
    unittest.main()
