"""Tests for global/site/camera policy inheritance from FrigateConfig."""

import unittest
from copy import deepcopy
from types import SimpleNamespace

from myVision.config import FrigateConfig
from myVision.scale.config_policy import (
    ConfigPolicyResolver,
    is_semantic_search_enabled,
    is_semantic_search_enabled_for_site,
    resolve_camera_policies,
    semantic_search_enabled_cameras,
)
from myVision.scale.policy import PolicyError


def _base_config() -> dict:
    return {
        "mqtt": {"host": "mqtt"},
        "cameras": {
            "cam-default": {
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            },
            "cam-site-a": {
                "site": "site-a",
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            },
            "cam-site-b": {
                "site": "site-b",
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.3:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            },
        },
    }


class TestScalePolicyInheritance(unittest.TestCase):
    def _config(self, *, semantic: bool = True) -> FrigateConfig:
        data = deepcopy(_base_config())
        data["semantic_search"] = {"enabled": semantic}
        data["sites"] = {
            "site-a": {"semantic_search": {"enabled": True}},
            "site-b": {"semantic_search": {"enabled": False}},
        }
        data["cameras"]["cam-site-a"]["semantic_search"] = {"enabled": False}
        data["cameras"]["cam-site-b"]["semantic_search"] = {"enabled": True}
        return FrigateConfig(**data)

    def test_global_false_overrides_site_and_camera(self) -> None:
        config = self._config(semantic=False)
        resolver = ConfigPolicyResolver(config)

        for camera_id in ("cam-default", "cam-site-a", "cam-site-b"):
            resolved = resolver.semantic_search_enabled(camera_id)
            self.assertFalse(resolved.value)
            self.assertEqual(resolved.source, "global")

    def test_global_true_without_overrides_enables_cameras(self) -> None:
        data = deepcopy(_base_config())
        data["semantic_search"] = {"enabled": True}
        data["sites"] = {"site-a": {}, "site-b": {}}
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        for camera_id in ("cam-default", "cam-site-a", "cam-site-b"):
            resolved = resolver.semantic_search_enabled(camera_id)
            self.assertTrue(resolved.value)
            self.assertEqual(resolved.source, "global")

    def test_site_and_camera_overrides_are_resolved(self) -> None:
        config = self._config(semantic=True)
        resolver = ConfigPolicyResolver(config)

        site_a = resolver.semantic_search_enabled("cam-site-a")
        self.assertFalse(site_a.value)
        self.assertEqual(site_a.source, "camera")

        site_b = resolver.semantic_search_enabled("cam-site-b")
        self.assertTrue(site_b.value)
        self.assertEqual(site_b.source, "camera")

        data = deepcopy(_base_config())
        data["semantic_search"] = {"enabled": True}
        data["sites"] = {
            "site-a": {"semantic_search": {"enabled": True}},
            "site-b": {"semantic_search": {"enabled": False}},
        }
        site_resolver = ConfigPolicyResolver(FrigateConfig(**data))
        site_a_camera = site_resolver.semantic_search_enabled("cam-site-a")
        self.assertTrue(site_a_camera.value)
        self.assertEqual(site_a_camera.source, "site")
        site_b_camera = site_resolver.semantic_search_enabled("cam-site-b")
        self.assertFalse(site_b_camera.value)
        self.assertEqual(site_b_camera.source, "site")

    def test_site_disabled_with_camera_explicit_enable(self) -> None:
        config = self._config(semantic=True)
        resolver = ConfigPolicyResolver(config)
        resolved = resolver.semantic_search_enabled("cam-site-b")

        self.assertTrue(resolved.value)
        self.assertEqual(resolved.source, "camera")

    def test_site_inherits_when_camera_does_not_override(self) -> None:
        data = deepcopy(_base_config())
        data["semantic_search"] = {"enabled": True}
        data["sites"] = {
            "site-a": {"semantic_search": {"enabled": False}},
            "site-b": {},
        }
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        resolved = resolver.semantic_search_enabled("cam-site-a")
        self.assertFalse(resolved.value)
        self.assertEqual(resolved.source, "site")

    def test_retention_precedence_and_sources(self) -> None:
        data = deepcopy(_base_config())
        data["retention_policy"] = {"template": "180d"}
        data["sites"] = {
            "site-a": {"retention_policy": {"template": "30d"}},
            "site-b": {},
        }
        data["cameras"]["cam-site-a"]["retention_policy"] = {
            "template": "custom",
            "retention_days": 45,
        }
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        camera_resolved = resolver.retention_days("cam-site-a")
        self.assertEqual(camera_resolved.value, 45)
        self.assertEqual(camera_resolved.source, "camera")

        site_resolved = resolver.retention_days("cam-site-b")
        self.assertEqual(site_resolved.value, 180)
        self.assertEqual(site_resolved.source, "global")

        default_resolved = resolver.retention_days("cam-default")
        self.assertEqual(default_resolved.value, 180)
        self.assertEqual(default_resolved.source, "global")

    def test_retention_site_override_inherited_by_camera(self) -> None:
        data = deepcopy(_base_config())
        data["sites"] = {
            "site-a": {"retention_policy": {"template": "30d"}},
            "site-b": {},
        }
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        resolved = resolver.retention_days("cam-site-a")
        self.assertEqual(resolved.value, 30)
        self.assertEqual(resolved.source, "site")

    def test_capacity_budget_merges_and_preserves_unset_values(self) -> None:
        data = deepcopy(_base_config())
        data["capacity_budget"] = {
            "max_cameras": 1000,
            "max_event_rate": 2000,
            "max_accelerator_slots": 4,
            "reserved_ratio": 0.25,
        }
        data["sites"] = {
            "site-a": {"capacity_budget": {"max_cameras": 120}},
            "site-b": {},
        }
        data["cameras"]["cam-site-a"]["capacity_budget"] = {
            "max_cameras": 5,
            "reserved_ratio": 0.1,
        }
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        camera_resolved = resolver.capacity_budget("cam-site-a")
        self.assertEqual(camera_resolved.source, "camera")
        self.assertEqual(camera_resolved.value["max_cameras"], 5)
        self.assertEqual(camera_resolved.value["max_event_rate"], 2000)
        self.assertEqual(camera_resolved.value["max_accelerator_slots"], 4)
        self.assertEqual(camera_resolved.value["reserved_ratio"], 0.1)

        site_resolved = resolver.capacity_budget("cam-site-b")
        self.assertEqual(site_resolved.source, "global")
        self.assertEqual(site_resolved.value["max_cameras"], 1000)
        self.assertEqual(site_resolved.value["reserved_ratio"], 0.25)

        default_resolved = resolver.capacity_budget("cam-default")
        self.assertEqual(default_resolved.source, "global")
        self.assertEqual(default_resolved.value["max_cameras"], 1000)

    def test_site_capacity_inherits_global_unset_fields(self) -> None:
        data = deepcopy(_base_config())
        data["capacity_budget"] = {
            "max_cameras": 1000,
            "max_embedding_rate": 200,
            "reserved_ratio": 0.25,
        }
        data["sites"] = {
            "site-a": {"capacity_budget": {"max_cameras": 120}},
            "site-b": {},
        }
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        resolved = resolver.capacity_budget("cam-site-a")
        self.assertEqual(resolved.source, "site")
        self.assertEqual(resolved.value["max_cameras"], 120)
        self.assertEqual(resolved.value["max_embedding_rate"], 200)
        self.assertEqual(resolved.value["reserved_ratio"], 0.25)

    def test_camera_groups_do_not_affect_effective_policy(self) -> None:
        data = deepcopy(_base_config())
        data["semantic_search"] = {"enabled": True}
        data["camera_groups"] = {
            "Display Group": {"cameras": ["cam-site-a", "cam-site-b"]}
        }
        data["sites"] = {
            "site-a": {"semantic_search": {"enabled": True}},
            "site-b": {},
        }
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        before_config = deepcopy(_base_config())
        before_config["semantic_search"] = {"enabled": True}
        before_config["sites"] = deepcopy(data["sites"])
        before = resolve_camera_policies(
            FrigateConfig(**before_config),
            "cam-site-a",
        )
        after = resolve_camera_policies(FrigateConfig(**data), "cam-site-a")

        self.assertEqual(
            before["semantic_search_enabled"], after["semantic_search_enabled"]
        )
        self.assertEqual(before["retention_days"], after["retention_days"])
        self.assertEqual(before["capacity_budget"], after["capacity_budget"])
        self.assertTrue(resolver.semantic_search_enabled("cam-site-a").value)

    def test_unknown_camera_raises_policy_error(self) -> None:
        resolver = ConfigPolicyResolver(self._config())

        with self.assertRaises(PolicyError):
            resolver.semantic_search_enabled("missing")
        with self.assertRaises(PolicyError):
            resolver.retention_days("missing")
        with self.assertRaises(PolicyError):
            resolver.capacity_budget("missing")

    def test_all_semantic_search_inheritance_combinations(self) -> None:
        for global_value in (False, True):
            for site_value in (None, True, False):
                for camera_value in (None, True, False):
                    with self.subTest(
                        global_value=global_value,
                        site_value=site_value,
                        camera_value=camera_value,
                    ):
                        config = SimpleNamespace(
                            semantic_search=SimpleNamespace(enabled=global_value),
                            sites={
                                "site-a": SimpleNamespace(
                                    semantic_search=SimpleNamespace(enabled=site_value)
                                )
                            },
                            cameras={
                                "cam-a": SimpleNamespace(
                                    site="site-a",
                                    semantic_search=SimpleNamespace(
                                        enabled=camera_value
                                    ),
                                )
                            },
                        )
                        resolver = ConfigPolicyResolver(config)
                        if not global_value:
                            expected, source = False, "global"
                        elif camera_value is not None:
                            expected, source = camera_value, "camera"
                        elif site_value is not None:
                            expected, source = site_value, "site"
                        else:
                            expected, source = True, "global"

                        resolved = resolver.semantic_search_enabled("cam-a")
                        self.assertEqual(resolved.value, expected)
                        self.assertEqual(resolved.source, source)
                        self.assertEqual(
                            is_semantic_search_enabled(config, "cam-a"),
                            expected,
                        )
                        self.assertEqual(
                            resolver.semantic_search_enabled_global().value,
                            global_value,
                        )

    def test_site_level_resolution_and_unknown_site(self) -> None:
        for global_value in (False, True):
            for site_value in (None, True, False):
                with self.subTest(
                    global_value=global_value,
                    site_value=site_value,
                ):
                    config = SimpleNamespace(
                        semantic_search=SimpleNamespace(enabled=global_value),
                        sites={
                            "site-a": SimpleNamespace(
                                semantic_search=SimpleNamespace(enabled=site_value)
                            )
                        },
                        cameras={},
                    )
                    resolver = ConfigPolicyResolver(config)
                    resolved = resolver.semantic_search_enabled_for_site("site-a")
                    if not global_value:
                        expected, source = False, "global"
                    elif site_value is not None:
                        expected, source = site_value, "site"
                    else:
                        expected, source = True, "global"
                    self.assertEqual(resolved.value, expected)
                    self.assertEqual(resolved.source, source)
                    self.assertEqual(
                        is_semantic_search_enabled_for_site(config, "site-a"),
                        expected,
                    )

        with self.assertRaises(PolicyError):
            ConfigPolicyResolver(self._config()).semantic_search_enabled_for_site(
                "missing"
            )

    def test_runtime_scope_helpers_filter_enabled_cameras(self) -> None:
        data = deepcopy(_base_config())
        data["semantic_search"] = {"enabled": True}
        data["sites"] = {
            "site-a": {"semantic_search": {"enabled": True}},
            "site-b": {"semantic_search": {"enabled": False}},
        }
        data["cameras"]["cam-site-a"]["semantic_search"] = {"enabled": False}
        config = FrigateConfig(**data)

        self.assertEqual(
            semantic_search_enabled_cameras(
                config,
                [
                    "cam-site-a",
                    "cam-default",
                    "cam-site-b",
                    "cam-default",
                ],
            ),
            ["cam-default"],
        )
        self.assertFalse(is_semantic_search_enabled(config, "missing"))
        self.assertTrue(is_semantic_search_enabled(config))
        self.assertTrue(is_semantic_search_enabled_for_site(config, "site-a"))
        self.assertFalse(is_semantic_search_enabled_for_site(config, "site-b"))

        config.semantic_search.enabled = False
        self.assertFalse(is_semantic_search_enabled(config))
        self.assertFalse(is_semantic_search_enabled(config, "cam-default"))
        self.assertEqual(
            semantic_search_enabled_cameras(config, ["cam-default"]),
            [],
        )

    def test_retention_asset_category_overrides_and_inheritance(self) -> None:
        data = deepcopy(_base_config())
        data["retention_policy"] = {"template": "180d"}
        data["sites"] = {
            "site-a": {"retention_policy": {"template": "90d"}},
            "site-b": {},
        }
        data["cameras"]["cam-site-a"]["retention_policy"] = {
            "asset_overrides": {"recordings": 7, "event_metadata": 30}
        }
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        assets = resolver.retention_assets("cam-site-a")
        self.assertEqual(assets["recordings"].value, 7)
        self.assertEqual(assets["recordings"].source, "camera")
        self.assertEqual(assets["event_metadata"].value, 30)
        self.assertEqual(assets["event_metadata"].source, "camera")
        self.assertEqual(assets["thumbnails"].value, 90)
        self.assertEqual(assets["thumbnails"].source, "site")
        self.assertEqual(assets["semantic_vectors"].value, 90)
        self.assertEqual(assets["semantic_vectors"].source, "site")

        other = resolver.retention_assets("cam-site-b")
        self.assertEqual(other["event_metadata"].value, 180)
        self.assertEqual(other["event_metadata"].source, "global")

        hint = resolver.retention_media_metadata_hint("cam-site-a")
        self.assertIsNotNone(hint)
        assert hint is not None
        self.assertIn("Event metadata retention is 30 days", hint)
        self.assertIn("recordings 7d", hint)
        self.assertIn("marked as expired", hint)

    def test_asset_only_site_override_preserves_global_scalar(self) -> None:
        data = deepcopy(_base_config())
        data["retention_policy"] = {"template": "180d"}
        data["sites"] = {
            "site-a": {"retention_policy": {"asset_overrides": {"thumbnails": 45}}},
            "site-b": {},
        }
        resolver = ConfigPolicyResolver(FrigateConfig(**data))

        scalar = resolver.retention_days("cam-site-a")
        self.assertEqual(scalar.value, 180)
        self.assertEqual(scalar.source, "global")
        assets = resolver.retention_assets("cam-site-a")
        self.assertEqual(assets["thumbnails"].value, 45)
        self.assertEqual(assets["thumbnails"].source, "site")
        self.assertEqual(assets["recordings"].value, 180)
        self.assertEqual(assets["recordings"].source, "global")
