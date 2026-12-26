"""Integration tests for the edge local incremental reconciler."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from myVision.config import FrigateConfig
from myVision.scale.config_state import ConfigState
from myVision.scale.desired_state import (
    DesiredStateManager,
    StaleDesiredStateError,
)
from myVision.scale.local_state import LocalStateStore
from myVision.scale.reconciler import (
    CameraActionKind,
    CameraSpec,
    InvalidReconcilePayloadError,
    InvalidReconcilerConfigError,
    LocalReconciler,
    ReconcileApplyError,
    ReconcileOutcome,
    ReconcilerClosedError,
)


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
                            "path": "rtsp://10.0.0.1:554/video",
                            "roles": ["detect"],
                        }
                    ]
                },
                "detect": {"height": 720, "width": 1280, "fps": 5},
            },
        },
    }


def camera_config_data() -> dict:
    return {
        "site": "site-a",
        "ffmpeg": {
            "inputs": [{"path": "rtsp://10.0.0.4:554/video", "roles": ["detect"]}]
        },
        "detect": {"height": 720, "width": 1280, "fps": 5},
    }


class TestLocalReconciler(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "local-state.sqlite3"
        self.now = [1000.0]
        self.store = LocalStateStore(self.path, clock=lambda: self.now[0])
        self.addCleanup(self.store.close)
        self.config_data = build_config_data()
        self.config = FrigateConfig(**copy.deepcopy(self.config_data))
        self.config_state = ConfigState(self.config)
        self.manager = DesiredStateManager(":memory:", clock=lambda: self.now[0])
        self.addCleanup(self.manager.close)
        self.validated: list[str] = []

        def validate_camera(camera_id: str, config: dict) -> None:
            self.validated.append(camera_id)
            detect = config.get("detect")
            if not isinstance(detect, dict):
                raise ValueError("detect config is required")
            fps = detect.get("fps")
            if isinstance(fps, bool) or not isinstance(fps, (int, float)) or fps <= 0:
                raise ValueError("detect fps must be positive")

        self.validate_camera = validate_camera

    def _make_reconciler(
        self,
        store: LocalStateStore | None = None,
    ) -> tuple[LocalReconciler, list[tuple[str, str]], list[CameraSpec]]:
        calls: list[tuple[str, str]] = []
        removed: list[CameraSpec] = []

        def add_camera(spec: CameraSpec) -> None:
            calls.append(("add", spec.camera_id))

        def update_camera(current: CameraSpec, previous: CameraSpec) -> None:
            self.assertEqual(current.camera_id, previous.camera_id)
            calls.append(("update", current.camera_id))

        def remove_camera(spec: CameraSpec) -> None:
            calls.append(("remove", spec.camera_id))
            removed.append(spec)

        reconciler = LocalReconciler(
            "edge-a",
            state_store=store,
            add_camera=add_camera,
            update_camera=update_camera,
            remove_camera=remove_camera,
            validate_camera=self.validate_camera,
            clock=lambda: self.now[0],
        )
        return reconciler, calls, removed

    def test_incremental_add_modify_remove_without_restarting_unrelated(self) -> None:
        reconciler, calls, removed = self._make_reconciler(self.store)
        self.addCleanup(reconciler.close)

        first_payload = self.manager.get_or_generate("edge-a", self.config_state)
        first = reconciler.reconcile(first_payload)
        self.assertEqual(first.outcome, ReconcileOutcome.APPLIED)
        self.assertEqual(
            [(action.action, action.camera_id) for action in first.actions],
            [
                (CameraActionKind.ADD, "front_door"),
                (CameraActionKind.ADD, "garage"),
            ],
        )
        self.assertEqual(first.unchanged_cameras, ())
        self.assertEqual(calls, [("add", "front_door"), ("add", "garage")])
        self.assertTrue(first.persisted)
        self.assertEqual(reconciler.running_cameras, ("front_door", "garage"))
        self.assertEqual(reconciler.applied_version, 1)
        stored = self.store.load_config(node_id="edge-a")
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored.version, 1)
        self.assertEqual(stored.snapshot, first_payload)

        noop = reconciler.reconcile(first_payload)
        self.assertEqual(noop.outcome, ReconcileOutcome.NOOP)
        self.assertEqual(noop.actions, ())
        self.assertEqual(noop.unchanged_cameras, ("front_door", "garage"))
        self.assertFalse(noop.persisted)
        self.assertEqual(calls, [("add", "front_door"), ("add", "garage")])

        self.config_data["cameras"]["patio"] = camera_config_data()
        self.config_state.update(FrigateConfig(**copy.deepcopy(self.config_data)))
        second_payload = self.manager.get_or_generate("edge-a", self.config_state)
        self.assertEqual(second_payload["desired_version"], 2)
        added = reconciler.reconcile(second_payload)
        self.assertEqual(added.outcome, ReconcileOutcome.APPLIED)
        self.assertEqual(
            [(action.action, action.camera_id) for action in added.actions],
            [(CameraActionKind.ADD, "patio")],
        )
        self.assertEqual(added.unchanged_cameras, ("front_door", "garage"))
        self.assertFalse(added.node_changed)
        self.assertEqual(
            calls, [("add", "front_door"), ("add", "garage"), ("add", "patio")]
        )
        self.assertEqual(removed, [])
        self.assertTrue(added.persisted)

        self.config_data["cameras"]["garage"]["detect"]["fps"] = 10
        self.config_state.update(FrigateConfig(**copy.deepcopy(self.config_data)))
        third_payload = self.manager.get_or_generate("edge-a", self.config_state)
        self.assertEqual(third_payload["desired_version"], 3)
        updated = reconciler.reconcile(third_payload)
        self.assertEqual(updated.outcome, ReconcileOutcome.APPLIED)
        self.assertEqual(len(updated.actions), 1)
        action = updated.actions[0]
        self.assertEqual(action.action, CameraActionKind.UPDATE)
        self.assertEqual(action.camera_id, "garage")
        self.assertIsNotNone(action.previous)
        assert action.previous is not None
        assert action.current is not None
        self.assertEqual(action.previous.config["detect"]["fps"], 5)
        self.assertEqual(action.current.config["detect"]["fps"], 10)
        self.assertIn("cameras.garage.config.detect.fps", action.changed_paths)
        self.assertEqual(updated.unchanged_cameras, ("front_door", "patio"))
        self.assertIn("cameras.garage.config.detect.fps", updated.changed_paths)
        self.assertEqual(
            calls,
            [
                ("add", "front_door"),
                ("add", "garage"),
                ("add", "patio"),
                ("update", "garage"),
            ],
        )

        del self.config_data["cameras"]["front_door"]
        self.config_state.update(FrigateConfig(**copy.deepcopy(self.config_data)))
        fourth_payload = self.manager.get_or_generate("edge-a", self.config_state)
        removed_result = reconciler.reconcile(fourth_payload)
        self.assertEqual(removed_result.outcome, ReconcileOutcome.APPLIED)
        self.assertEqual(
            [(item.action, item.camera_id) for item in removed_result.actions],
            [(CameraActionKind.REMOVE, "front_door")],
        )
        self.assertEqual([spec.camera_id for spec in removed], ["front_door"])
        self.assertEqual(removed_result.unchanged_cameras, ("garage", "patio"))
        self.assertEqual(reconciler.running_cameras, ("garage", "patio"))
        self.assertEqual(calls[-1], ("remove", "front_door"))
        stored_latest = self.store.load_config(node_id="edge-a")
        self.assertIsNotNone(stored_latest)
        assert stored_latest is not None
        self.assertEqual(stored_latest.version, 4)
        self.assertEqual(
            sorted(camera["camera_id"] for camera in stored_latest.snapshot["cameras"]),
            ["garage", "patio"],
        )

        self.config_data["edge_nodes"]["edge-a"]["capabilities"] = ["gpu", "h265"]
        self.config_state.update(FrigateConfig(**copy.deepcopy(self.config_data)))
        fifth_payload = self.manager.get_or_generate("edge-a", self.config_state)
        node_updated = reconciler.reconcile(fifth_payload)
        self.assertEqual(node_updated.outcome, ReconcileOutcome.APPLIED)
        self.assertEqual(node_updated.actions, ())
        self.assertTrue(node_updated.node_changed)
        self.assertIn("node.capabilities", node_updated.changed_paths)
        self.assertEqual(
            calls[-1],
            ("remove", "front_door"),
            "node-only changes must not restart cameras",
        )

    def test_invalid_config_rejected_and_last_valid_config_preserved(self) -> None:
        reconciler, calls, _removed = self._make_reconciler(self.store)
        self.addCleanup(reconciler.close)

        payload = self.manager.get_or_generate("edge-a", self.config_state)
        reconciler.reconcile(payload)
        self.assertEqual(calls, [("add", "front_door"), ("add", "garage")])
        baseline_calls = list(calls)

        invalid_payload = copy.deepcopy(payload)
        invalid_payload["desired_version"] = 2
        invalid_payload["config_version"] = 2
        invalid_payload["etag"] = '"cfg-2-invalid"'
        garage = next(
            camera
            for camera in invalid_payload["cameras"]
            if camera["camera_id"] == "garage"
        )
        garage["config"]["detect"]["fps"] = 0
        with self.assertRaises(InvalidReconcilePayloadError) as context:
            reconciler.reconcile(invalid_payload)
        self.assertEqual(context.exception.camera_id, "garage")
        self.assertIn("fps must be positive", str(context.exception))
        self.assertEqual(calls, baseline_calls)
        self.assertEqual(reconciler.applied_version, 1)
        self.assertEqual(reconciler.running_cameras, ("front_door", "garage"))
        rejection_status = reconciler.status()
        self.assertEqual(rejection_status.last_rejected_version, 2)
        self.assertIn("fps must be positive", rejection_status.last_error or "")
        stored = self.store.load_config(node_id="edge-a")
        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored.version, 1)
        self.assertEqual(stored.snapshot, payload)

        structurally_invalid = copy.deepcopy(invalid_payload)
        structurally_invalid["cameras"][0]["config"] = "broken"
        with self.assertRaises(InvalidReconcilePayloadError):
            reconciler.reconcile(structurally_invalid)
        self.assertEqual(reconciler.applied_version, 1)
        self.assertEqual(calls, baseline_calls)

        duplicate_camera = copy.deepcopy(payload)
        duplicate_camera["desired_version"] = 2
        duplicate_camera["cameras"].append(
            copy.deepcopy(duplicate_camera["cameras"][0])
        )
        with self.assertRaises(InvalidReconcilePayloadError):
            reconciler.reconcile(duplicate_camera)
        self.assertEqual(calls, baseline_calls)

        self.config_data["cameras"]["garage"]["detect"]["fps"] = 7
        self.config_state.update(FrigateConfig(**copy.deepcopy(self.config_data)))
        valid_second = self.manager.get_or_generate("edge-a", self.config_state)
        result = reconciler.reconcile(valid_second)
        self.assertEqual(result.outcome, ReconcileOutcome.APPLIED)
        self.assertEqual(
            [(action.action, action.camera_id) for action in result.actions],
            [(CameraActionKind.UPDATE, "garage")],
        )
        self.assertEqual(reconciler.applied_version, 2)
        status = reconciler.status()
        self.assertIsNone(status.last_error)
        self.assertIsNone(status.last_rejected_version)
        stored_second = self.store.load_config(node_id="edge-a")
        self.assertIsNotNone(stored_second)
        assert stored_second is not None
        self.assertEqual(stored_second.version, 2)
        self.assertEqual(stored_second.snapshot, valid_second)

        stale_calls = list(calls)
        with self.assertRaises(StaleDesiredStateError) as stale:
            reconciler.reconcile(payload)
        self.assertEqual(stale.exception.received_version, 1)
        self.assertEqual(stale.exception.applied_version, 2)
        self.assertEqual(calls, stale_calls)
        stored_after_stale = self.store.load_config(node_id="edge-a")
        self.assertIsNotNone(stored_after_stale)
        assert stored_after_stale is not None
        self.assertEqual(stored_after_stale.version, 2)

        conflicting = copy.deepcopy(valid_second)
        garage_entry = next(
            camera
            for camera in conflicting["cameras"]
            if camera["camera_id"] == "garage"
        )
        garage_entry["config"]["detect"]["fps"] = 99
        with self.assertRaises(InvalidReconcilePayloadError):
            reconciler.reconcile(conflicting)
        self.assertEqual(calls, stale_calls)
        self.assertEqual(reconciler.applied_version, 2)

        wrong_node = copy.deepcopy(valid_second)
        wrong_node["node_id"] = "edge-b"
        with self.assertRaises(InvalidReconcilePayloadError):
            reconciler.reconcile(wrong_node)
        with self.assertRaises(InvalidReconcilePayloadError):
            reconciler.reconcile(copy.deepcopy(valid_second) | {"desired_version": 0})
        with self.assertRaises(InvalidReconcilePayloadError):
            reconciler.reconcile(copy.deepcopy(valid_second) | {"etag": ""})

    def test_offline_restart_restores_last_valid_and_reconverges(self) -> None:
        store_path = Path(self.tmp.name) / "offline.sqlite3"
        store1 = LocalStateStore(store_path, clock=lambda: self.now[0])
        reconciler, calls, _removed = self._make_reconciler(store1)
        first_payload = self.manager.get_or_generate("edge-a", self.config_state)
        reconciler.reconcile(first_payload)
        reconciler.close()
        store1.close()
        self.assertEqual(calls, [("add", "front_door"), ("add", "garage")])

        store2 = LocalStateStore(store_path, clock=lambda: self.now[0])
        self.addCleanup(store2.close)
        offline_calls: list[str] = []
        offline = LocalReconciler(
            "edge-a",
            state_store=store2,
            add_camera=lambda spec: offline_calls.append(f"add:{spec.camera_id}"),
            update_camera=lambda current, previous: offline_calls.append(
                f"update:{current.camera_id}"
            ),
            remove_camera=lambda spec: offline_calls.append(f"remove:{spec.camera_id}"),
            validate_camera=self.validate_camera,
            clock=lambda: self.now[0],
        )
        self.addCleanup(offline.close)
        self.assertEqual(offline.applied_version, 1)
        self.assertEqual(offline.running_cameras, ())
        self.assertEqual(offline_calls, [])
        self.assertIsNotNone(offline.current_state)
        restored = offline.restore_persisted()
        self.assertIsNotNone(restored)
        assert restored is not None
        self.assertEqual(restored.outcome, ReconcileOutcome.RESTORED)
        self.assertEqual(
            [action.camera_id for action in restored.actions],
            ["front_door", "garage"],
        )
        self.assertFalse(restored.persisted)
        self.assertEqual(offline.running_cameras, ("front_door", "garage"))
        self.assertEqual(offline_calls, ["add:front_door", "add:garage"])

        self.assertEqual(offline.restore_persisted().outcome, ReconcileOutcome.NOOP)  # type: ignore[union-attr]
        self.assertEqual(offline_calls, ["add:front_door", "add:garage"])

        self.config_data["cameras"]["patio"] = camera_config_data()
        self.config_data["cameras"]["garage"]["detect"]["fps"] = 9
        self.config_state.update(FrigateConfig(**copy.deepcopy(self.config_data)))
        reconnect_payload = self.manager.get_or_generate("edge-a", self.config_state)
        self.assertEqual(reconnect_payload["desired_version"], 2)
        reconverged = offline.reconcile(reconnect_payload)
        self.assertEqual(reconverged.outcome, ReconcileOutcome.APPLIED)
        self.assertEqual(
            [(action.action, action.camera_id) for action in reconverged.actions],
            [
                (CameraActionKind.UPDATE, "garage"),
                (CameraActionKind.ADD, "patio"),
            ],
        )
        self.assertEqual(reconverged.unchanged_cameras, ("front_door",))
        self.assertTrue(reconverged.persisted)
        self.assertEqual(offline_calls[-2:], ["update:garage", "add:patio"])
        self.assertEqual(offline.running_cameras, ("front_door", "garage", "patio"))
        offline.close()
        store2.close()

        store3 = LocalStateStore(store_path, clock=lambda: self.now[0])
        self.addCleanup(store3.close)
        restart_calls: list[str] = []
        restarted = LocalReconciler(
            "edge-a",
            state_store=store3,
            add_camera=lambda spec: restart_calls.append(spec.camera_id),
            validate_camera=self.validate_camera,
            clock=lambda: self.now[0],
        )
        self.addCleanup(restarted.close)
        restored_again = restarted.restore_persisted()
        self.assertIsNotNone(restored_again)
        assert restored_again is not None
        self.assertEqual(restored_again.outcome, ReconcileOutcome.RESTORED)
        self.assertEqual(restored_again.applied_version, 2)
        self.assertEqual(restart_calls, ["front_door", "garage", "patio"])
        self.assertEqual(restarted.running_cameras, ("front_door", "garage", "patio"))
        with self.assertRaises(StaleDesiredStateError):
            restarted.reconcile(first_payload)

        empty_store = LocalStateStore(
            Path(self.tmp.name) / "empty.sqlite3", clock=lambda: self.now[0]
        )
        self.addCleanup(empty_store.close)
        empty_reconciler = LocalReconciler("edge-a", state_store=empty_store)
        self.addCleanup(empty_reconciler.close)
        self.assertIsNone(empty_reconciler.restore_persisted())
        self.assertEqual(empty_reconciler.applied_version, 0)
        self.assertEqual(empty_reconciler.status().desired_version, 0)

    def test_validation_callback_failure_and_closed_state(self) -> None:
        for kwargs in (
            {"node_id": ""},
            {"node_id": "edge a"},
            {"node_id": "edge/a"},
            {"node_id": "edge-a", "clock": "now"},
            {"node_id": "edge-a", "add_camera": "bad"},
            {"node_id": "edge-a", "update_camera": "bad"},
            {"node_id": "edge-a", "remove_camera": "bad"},
            {"node_id": "edge-a", "validate_camera": "bad"},
        ):
            with self.subTest(kwargs=kwargs):
                node_id = kwargs.pop("node_id")
                with self.assertRaises(InvalidReconcilerConfigError):
                    LocalReconciler(node_id, **kwargs)  # type: ignore[arg-type]

        applied: list[str] = []

        def failing_add(spec: CameraSpec) -> None:
            if spec.camera_id == "garage":
                raise RuntimeError("pipeline start failed")
            applied.append(spec.camera_id)

        store_path = Path(self.tmp.name) / "failure.sqlite3"
        with LocalStateStore(store_path, clock=lambda: self.now[0]) as store:
            reconciler = LocalReconciler(
                "edge-a",
                state_store=store,
                add_camera=failing_add,
                clock=lambda: self.now[0],
            )
            payload = self.manager.get_or_generate("edge-a", self.config_state)
            with self.assertRaises(ReconcileApplyError) as context:
                reconciler.reconcile(payload)
            self.assertEqual(context.exception.camera_id, "garage")
            self.assertIn("pipeline start failed", str(context.exception))
            self.assertEqual(applied, ["front_door"])
            self.assertEqual(reconciler.applied_version, 0)
            self.assertEqual(reconciler.running_cameras, ("front_door",))
            self.assertIn("pipeline start failed", reconciler.status().last_error or "")
            self.assertIsNone(store.load_config(node_id="edge-a"))
            reconciler.close()
            self.assertTrue(reconciler.closed)
            with self.assertRaises(ReconcilerClosedError):
                reconciler.reconcile(payload)
            with self.assertRaises(ReconcilerClosedError):
                reconciler.status()
            with self.assertRaises(ReconcilerClosedError):
                reconciler.restore_persisted()
            with self.assertRaises(ReconcilerClosedError):
                _ = reconciler.applied_version
            with self.assertRaises(ReconcilerClosedError):
                _ = reconciler.running_cameras
            with self.assertRaises(ReconcilerClosedError):
                _ = reconciler.current_state

            with LocalReconciler("edge-a") as context_reconciler:
                self.assertFalse(context_reconciler.closed)
            self.assertTrue(context_reconciler.closed)

            with LocalReconciler(
                "edge-a",
                validate_camera=lambda camera_id, config: (_ for _ in ()).throw(
                    ValueError("bad validator")
                ),
            ) as rejecting:
                rejected_payload = copy.deepcopy(payload)
                rejected_payload["desired_version"] = 5
                rejected_payload["config_version"] = 5
                rejected_payload["etag"] = '"cfg-5"'
                with self.assertRaises(InvalidReconcilePayloadError):
                    rejecting.reconcile(rejected_payload)
                self.assertEqual(rejecting.status().last_rejected_version, 5)
                self.assertEqual(rejecting.applied_version, 0)


if __name__ == "__main__":
    unittest.main()
