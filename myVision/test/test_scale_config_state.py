"""Unit tests for versioned configuration state and desired state rendering."""

import copy
import unittest

from myVision.config import FrigateConfig
from myVision.scale.config_policy import resolve_camera_policies
from myVision.scale.config_query import ConfigQueryError, ConfigScope
from myVision.scale.config_state import ConfigState, matches_if_none_match
from myVision.util.builtin import clean_camera_user_pass


def build_config_data() -> dict:
    return {
        "mqtt": {"host": "mqtt"},
        "deployment": {"mode": "all-in-one"},
        "semantic_search": {"enabled": True},
        "sites": {
            "site-a": {
                "name": "Site A",
                "semantic_search": {"enabled": True},
                "retention_policy": {"template": "30d"},
            },
            "site-b": {
                "name": "Site B",
                "semantic_search": {"enabled": False},
            },
        },
        "edge_nodes": {
            "edge-a": {"site": "site-a", "capabilities": ["gpu"]},
            "edge-b": {"site": "site-b", "capabilities": ["npu"]},
        },
        "cameras": {
            "garage": {
                "site": "site-a",
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.3:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 720, "width": 1280, "fps": 5},
            },
            "front_door": {
                "site": "site-a",
                "semantic_search": {"enabled": False},
                "ffmpeg": {
                    "inputs": [
                        {
                            "path": "rtsp://camuser:secret@10.0.0.1:554/video",
                            "roles": ["detect"],
                        }
                    ]
                },
                "detect": {"height": 720, "width": 1280, "fps": 5},
            },
            "back_yard": {
                "site": "site-b",
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 720, "width": 1280, "fps": 5},
            },
        },
    }


class TestScaleConfigState(unittest.TestCase):
    def setUp(self) -> None:
        self.data = build_config_data()
        self.config = FrigateConfig(**copy.deepcopy(self.data))
        self.state = ConfigState(self.config)

    def test_initial_version_and_unchanged_update(self) -> None:
        self.assertEqual(self.state.version, 1)
        etag = self.state.etag()
        self.assertTrue(etag.startswith('"cfg-1-'))

        unchanged = FrigateConfig(**copy.deepcopy(self.data))
        self.assertFalse(self.state.update(unchanged))
        self.assertEqual(self.state.version, 1)
        self.assertEqual(self.state.etag(), etag)

        changed_data = copy.deepcopy(self.data)
        changed_data["cameras"]["back_yard"]["detect"]["fps"] = 10
        changed = FrigateConfig(**changed_data)
        self.assertTrue(self.state.update(changed))
        self.assertEqual(self.state.version, 2)
        self.assertNotEqual(self.state.etag(), etag)
        self.assertEqual(self.state.config.cameras["back_yard"].detect.fps, 10)

    def test_etag_varies_by_role_scope_and_node(self) -> None:
        base = self.state.etag()
        self.assertEqual(base, self.state.etag())
        self.assertNotEqual(base, self.state.etag(role="viewer"))
        self.assertNotEqual(base, self.state.etag(ConfigScope(site_id="site-a")))
        self.assertNotEqual(base, self.state.etag(ConfigScope(camera_id="front_door")))
        self.assertNotEqual(base, self.state.etag(node_id="edge-a"))

    def test_matches_if_none_match(self) -> None:
        etag = self.state.etag()
        self.assertFalse(matches_if_none_match(None, etag))
        self.assertFalse(matches_if_none_match("", etag))
        self.assertFalse(matches_if_none_match('"other"', etag))
        self.assertTrue(matches_if_none_match("*", etag))
        self.assertTrue(matches_if_none_match(etag, etag))
        self.assertTrue(matches_if_none_match(f"W/{etag}", etag))
        self.assertTrue(matches_if_none_match(f'"other", {etag}', etag))
        bare = etag.strip('"')
        self.assertTrue(matches_if_none_match(bare, etag))

    def test_changes_since_reports_paths_and_full_reload(self) -> None:
        self.assertEqual(self.state.changes_since(1)["changes"], [])
        self.assertFalse(self.state.changes_since(1)["full_reload"])

        changed_data = copy.deepcopy(self.data)
        changed_data["cameras"]["back_yard"]["detect"]["fps"] = 10
        changed_data["sites"]["site-a"]["name"] = "Site A Renamed"
        self.assertTrue(self.state.update(FrigateConfig(**copy.deepcopy(changed_data))))

        changes = self.state.changes_since(1)
        self.assertFalse(changes["full_reload"])
        self.assertEqual(changes["version"], 2)
        paths = {entry["path"] for entry in changes["changes"]}
        self.assertIn("cameras.back_yard.detect.fps", paths)
        self.assertIn("sites.site-a.name", paths)
        actions = {entry["path"]: entry["action"] for entry in changes["changes"]}
        self.assertEqual(actions["cameras.back_yard.detect.fps"], "updated")

        site_a_changes = self.state.changes_since(1, ConfigScope(site_id="site-a"))
        site_a_paths = {entry["path"] for entry in site_a_changes["changes"]}
        self.assertIn("sites.site-a.name", site_a_paths)
        self.assertNotIn("cameras.back_yard.detect.fps", site_a_paths)

        site_b_changes = self.state.changes_since(1, ConfigScope(site_id="site-b"))
        site_b_paths = {entry["path"] for entry in site_b_changes["changes"]}
        self.assertIn("cameras.back_yard.detect.fps", site_b_paths)
        self.assertNotIn("sites.site-a.name", site_b_paths)

        self.assertTrue(self.state.changes_since(None)["full_reload"])
        self.assertTrue(self.state.changes_since(0)["full_reload"])
        self.assertTrue(self.state.changes_since(99)["full_reload"])

    def test_history_limit_expires_old_versions(self) -> None:
        state = ConfigState(self.config, history_limit=2)
        data2 = copy.deepcopy(self.data)
        data2["cameras"]["back_yard"]["detect"]["fps"] = 6
        state.update(FrigateConfig(**data2))
        data3 = copy.deepcopy(data2)
        data3["cameras"]["back_yard"]["detect"]["fps"] = 7
        state.update(FrigateConfig(**data3))
        self.assertEqual(state.version, 3)

        self.assertTrue(state.changes_since(1)["full_reload"])
        since_two = state.changes_since(2)
        self.assertFalse(since_two["full_reload"])
        changed_paths = {entry["path"] for entry in since_two["changes"]}
        self.assertIn("cameras.back_yard.detect.fps", changed_paths)
        self.assertTrue(
            all(path.startswith("cameras.back_yard.") for path in changed_paths)
        )

    def test_filter_config_for_scope(self) -> None:
        payload = self.state.snapshot
        full = self.state.filter_config_for_scope(payload, None)
        self.assertEqual(set(full["cameras"]), {"front_door", "garage", "back_yard"})

        site_view = self.state.filter_config_for_scope(
            payload, ConfigScope(site_id="site-a")
        )
        self.assertEqual(set(site_view["cameras"]), {"front_door", "garage"})
        self.assertEqual(set(site_view["sites"]), {"site-a"})
        self.assertEqual(set(site_view["edge_nodes"]), {"edge-a"})
        self.assertIn("deployment", site_view)
        self.assertIn("mqtt", site_view)

        camera_view = self.state.filter_config_for_scope(
            payload, ConfigScope(camera_id="front_door")
        )
        self.assertEqual(set(camera_view["cameras"]), {"front_door"})
        self.assertEqual(set(camera_view["sites"]), {"site-a"})
        self.assertEqual(set(camera_view["edge_nodes"]), {"edge-a"})

        with self.assertRaises(ConfigQueryError):
            self.state.filter_config_for_scope(
                payload, ConfigScope(site_id="site-b", camera_id="front_door")
            )
        with self.assertRaises(ConfigQueryError):
            self.state.filter_config_for_scope(
                payload, ConfigScope(camera_id="missing")
            )
        with self.assertRaises(ConfigQueryError):
            self.state.filter_config_for_scope(payload, ConfigScope(site_id="missing"))

    def test_render_desired_state_contents(self) -> None:
        desired = self.state.render_desired_state("edge-a")
        self.assertEqual(desired["node_id"], "edge-a")
        self.assertEqual(desired["site_id"], "site-a")
        self.assertEqual(desired["config_version"], 1)
        self.assertEqual(desired["etag"], self.state.etag(node_id="edge-a"))
        self.assertEqual(desired["node"]["capabilities"], ["gpu"])

        camera_ids = [camera["camera_id"] for camera in desired["cameras"]]
        self.assertEqual(camera_ids, ["front_door", "garage"])

        resolved = {
            camera_id: resolve_camera_policies(self.config, camera_id)
            for camera_id in camera_ids
        }
        for camera in desired["cameras"]:
            camera_id = camera["camera_id"]
            for name, policy in resolved[camera_id].items():
                self.assertEqual(camera["policies"][name]["value"], policy.value)
                self.assertEqual(camera["policies"][name]["source"], policy.source)

        front_door = next(
            camera
            for camera in desired["cameras"]
            if camera["camera_id"] == "front_door"
        )
        self.assertFalse(front_door["policies"]["semantic_search_enabled"]["value"])
        self.assertEqual(
            front_door["policies"]["semantic_search_enabled"]["source"], "camera"
        )
        self.assertEqual(
            front_door["config"]["ffmpeg"]["inputs"][0]["path"],
            clean_camera_user_pass("rtsp://camuser:secret@10.0.0.1:554/video"),
        )
        self.assertNotIn("secret", front_door["config"]["ffmpeg"]["inputs"][0]["path"])

        garage = next(
            camera for camera in desired["cameras"] if camera["camera_id"] == "garage"
        )
        self.assertTrue(garage["policies"]["semantic_search_enabled"]["value"])
        self.assertEqual(
            garage["policies"]["semantic_search_enabled"]["source"], "site"
        )

        with self.assertRaises(ConfigQueryError):
            self.state.render_desired_state("missing-node")

    def test_legacy_config_without_sites_still_works(self) -> None:
        legacy = FrigateConfig(
            **{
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
                        "detect": {"height": 1080, "width": 1920, "fps": 5},
                    }
                },
            }
        )
        state = ConfigState(legacy)
        self.assertEqual(state.version, 1)
        self.assertEqual(
            state.filter_config_for_scope(state.snapshot, None)["cameras"].keys(),
            {"back"},
        )
        self.assertEqual(state.changes_since(1)["changes"], [])
        with self.assertRaises(ConfigQueryError):
            state.render_desired_state("edge-x")


if __name__ == "__main__":
    unittest.main()
