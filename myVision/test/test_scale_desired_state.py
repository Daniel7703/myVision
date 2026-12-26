"""Unit tests for versioned desired state, acknowledgements, and edge ordering."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from myVision.config import FrigateConfig
from myVision.scale.config_state import ConfigState
from myVision.scale.desired_state import (
    ConvergenceState,
    DesiredStateClosedError,
    DesiredStateError,
    DesiredStateManager,
    DesiredStateNotFoundError,
    EdgeApplyOutcome,
    EdgeDesiredStateApplier,
    InvalidDesiredStateError,
    StaleDesiredStateError,
)
from myVision.scale.node_registry import NodeRegistry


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


class TestDesiredState(unittest.TestCase):
    def setUp(self) -> None:
        self.data = build_config_data()
        self.config = FrigateConfig(**copy.deepcopy(self.data))
        self.config_state = ConfigState(self.config)
        self.now = [100.0]
        self.manager = DesiredStateManager(
            ":memory:",
            clock=lambda: self.now[0],
        )
        self.addCleanup(self.manager.close)

    def test_version_generation_and_monotonic_updates_per_node(self) -> None:
        first = self.manager.get_or_generate("edge-a", self.config_state)
        self.assertEqual(first["node_id"], "edge-a")
        self.assertEqual(first["site_id"], "site-a")
        self.assertEqual(first["desired_version"], 1)
        self.assertEqual(first["config_version"], 1)
        self.assertEqual(first["etag"], self.config_state.etag(node_id="edge-a"))
        self.assertEqual(
            [camera["camera_id"] for camera in first["cameras"]],
            ["front_door", "garage"],
        )
        self.assertEqual(
            [allocation["camera_id"] for allocation in first["camera_allocations"]],
            ["front_door", "garage"],
        )
        self.assertTrue(
            all(
                allocation["site_id"] == "site-a"
                for allocation in first["camera_allocations"]
            )
        )
        self.assertIsNone(first["lease"])
        self.assertNotIn(
            "secret", first["cameras"][0]["config"]["ffmpeg"]["inputs"][0]["path"]
        )

        unchanged = self.manager.get_or_generate("edge-a", self.config_state)
        self.assertEqual(unchanged, first)
        self.assertEqual(self.manager.require_status("edge-a").desired_version, 1)

        other = self.manager.get_or_generate("edge-b", self.config_state)
        self.assertEqual(other["desired_version"], 1)
        self.assertEqual(other["site_id"], "site-b")
        self.assertEqual(
            [camera["camera_id"] for camera in other["cameras"]],
            ["back_yard"],
        )

        changed_data = copy.deepcopy(self.data)
        changed_data["cameras"]["garage"]["detect"]["fps"] = 10
        changed = FrigateConfig(**changed_data)
        self.assertTrue(self.config_state.update(changed))

        second = self.manager.get_or_generate("edge-a", self.config_state)
        self.assertEqual(second["desired_version"], 2)
        self.assertEqual(second["config_version"], 2)
        self.assertNotEqual(second["etag"], first["etag"])
        status = self.manager.require_status("edge-a")
        self.assertEqual(status.desired_version, 2)
        self.assertIsNone(status.applied_version)
        self.assertEqual(status.convergence_state, ConvergenceState.PENDING)
        self.assertEqual(status.pending_changes, ("cameras",))
        self.assertEqual(
            self.manager.get_or_generate("edge-b", self.config_state)[
                "desired_version"
            ],
            1,
        )
        self.assertEqual(self.manager.require_status("edge-b").desired_version, 1)
        self.assertIsNone(self.manager.get_desired_state("missing"))
        with self.assertRaises(DesiredStateNotFoundError):
            self.manager.status("missing")

    def test_ack_apply_failure_and_condition_status(self) -> None:
        payload = self.manager.get_or_generate("edge-a", self.config_state)
        pending = self.manager.require_status("edge-a")
        self.assertFalse(pending.converged)
        self.assertEqual(pending.convergence_state, ConvergenceState.PENDING)
        converged_condition = pending.conditions[0]
        self.assertEqual(converged_condition["type"], "Converged")
        self.assertEqual(converged_condition["status"], "False")
        self.assertEqual(converged_condition["reason"], "pending")
        self.assertEqual(pending.conditions[1]["type"], "NodeConnected")
        self.assertEqual(pending.conditions[1]["status"], "Unknown")

        self.now[0] = 101.0
        applying = self.manager.report(
            "edge-a",
            version=payload["desired_version"],
            state=ConvergenceState.APPLYING,
        )
        self.assertEqual(applying.convergence_state, ConvergenceState.APPLYING)
        self.assertEqual(applying.last_reported_at, 101.0)
        self.assertEqual(applying.conditions[0]["status"], "False")

        self.now[0] = 102.0
        acknowledged = self.manager.acknowledge("edge-a", 1)
        self.assertTrue(acknowledged.converged)
        self.assertEqual(acknowledged.convergence_state, ConvergenceState.CONVERGED)
        self.assertEqual(acknowledged.applied_version, 1)
        self.assertEqual(acknowledged.desired_version, 1)
        self.assertEqual(acknowledged.pending_changes, ())
        self.assertIsNone(acknowledged.error)
        self.assertEqual(acknowledged.conditions[0]["status"], "True")
        self.assertEqual(acknowledged.conditions[0]["reason"], "converged")
        self.assertEqual(acknowledged.last_reported_at, 102.0)

        changed_data = copy.deepcopy(self.data)
        changed_data["cameras"]["garage"]["detect"]["fps"] = 12
        self.config_state.update(FrigateConfig(**changed_data))
        payload2 = self.manager.get_or_generate("edge-a", self.config_state)
        self.assertEqual(payload2["desired_version"], 2)
        pending_again = self.manager.require_status("edge-a")
        self.assertEqual(pending_again.applied_version, 1)
        self.assertEqual(pending_again.convergence_state, ConvergenceState.PENDING)
        self.assertFalse(pending_again.converged)
        self.assertEqual(pending_again.pending_changes, ("cameras",))

        self.now[0] = 110.0
        failed = self.manager.report(
            "edge-a",
            version=2,
            state=ConvergenceState.APPLY_FAILED,
            applied_version=1,
            error="camera config rejected by supervisor",
        )
        self.assertEqual(failed.convergence_state, ConvergenceState.APPLY_FAILED)
        self.assertFalse(failed.converged)
        self.assertEqual(failed.applied_version, 1)
        self.assertEqual(failed.error, "camera config rejected by supervisor")
        self.assertEqual(failed.pending_changes, ("cameras",))
        self.assertEqual(failed.conditions[0]["reason"], "apply_failed")
        self.assertEqual(failed.conditions[0]["status"], "False")

        rejected = self.manager.report(
            "edge-a",
            version=2,
            state=ConvergenceState.CONFIG_REJECTED,
            error="invalid camera allocation",
        )
        self.assertEqual(rejected.convergence_state, ConvergenceState.CONFIG_REJECTED)
        self.assertEqual(rejected.error, "invalid camera allocation")
        self.assertEqual(rejected.conditions[0]["reason"], "config_rejected")

        with self.assertRaises(StaleDesiredStateError) as context:
            self.manager.report(
                "edge-a",
                version=1,
                state=ConvergenceState.CONVERGED,
            )
        self.assertEqual(context.exception.received_version, 1)
        self.assertEqual(context.exception.applied_version, 2)

        with self.assertRaises(InvalidDesiredStateError):
            self.manager.report("edge-a", version=3, state=ConvergenceState.CONVERGED)
        with self.assertRaises(InvalidDesiredStateError):
            self.manager.report("edge-a", version=2, state=ConvergenceState.NODE_LOST)
        with self.assertRaises(InvalidDesiredStateError):
            self.manager.acknowledge("edge-a", 3)
        with self.assertRaises(InvalidDesiredStateError):
            self.manager.acknowledge("edge-a", 0)
        late_ack = self.manager.acknowledge("edge-a", 1)
        self.assertEqual(late_ack.applied_version, 1)
        self.assertEqual(late_ack.convergence_state, ConvergenceState.PENDING)
        self.assertNotEqual(late_ack.convergence_state, ConvergenceState.CONVERGED)

    def test_connectivity_conditions_use_node_registry(self) -> None:
        registry = NodeRegistry(
            ":memory:",
            clock=lambda: self.now[0],
            heartbeat_timeout=10.0,
        )
        self.addCleanup(registry.close)
        manager = DesiredStateManager(
            ":memory:",
            clock=lambda: self.now[0],
            node_registry=registry,
        )
        self.addCleanup(manager.close)
        payload = manager.get_or_generate("edge-a", self.config_state)

        unregistered = manager.require_status("edge-a")
        self.assertEqual(unregistered.convergence_state, ConvergenceState.DISCONNECTED)
        self.assertFalse(unregistered.converged)
        self.assertEqual(unregistered.conditions[1]["status"], "False")
        self.assertEqual(unregistered.conditions[1]["reason"], "NodeNotRegistered")

        registry.register_node("edge-a", site_id="site-a")
        manager.acknowledge("edge-a", payload["desired_version"])
        connected = manager.require_status("edge-a")
        self.assertEqual(connected.convergence_state, ConvergenceState.CONVERGED)
        self.assertTrue(connected.converged)
        self.assertEqual(connected.conditions[1]["status"], "True")
        self.assertEqual(connected.conditions[1]["reason"], "HeartbeatActive")

        registry.heartbeat("edge-a", reported_healthy=False)
        unhealthy = manager.require_status("edge-a")
        self.assertEqual(unhealthy.convergence_state, ConvergenceState.DISCONNECTED)
        self.assertEqual(unhealthy.conditions[1]["reason"], "NodeReportedUnhealthy")

        registry.heartbeat("edge-a")
        self.now[0] = 125.0
        lost = manager.require_status("edge-a")
        self.assertEqual(lost.convergence_state, ConvergenceState.NODE_LOST)
        self.assertFalse(lost.converged)
        self.assertEqual(lost.conditions[1]["reason"], "HeartbeatTimeout")
        self.assertEqual(lost.conditions[0]["reason"], "node_lost")

        self.manager = manager

    def test_manager_and_edge_applier_persistence_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager_path = Path(directory) / "desired.sqlite3"
            edge_path = Path(directory) / "edge.sqlite3"
            manager = DesiredStateManager(manager_path, clock=lambda: self.now[0])
            payload1 = manager.get_or_generate("edge-a", self.config_state)
            manager.acknowledge("edge-a", 1)
            changed = copy.deepcopy(self.data)
            changed["cameras"]["garage"]["detect"]["fps"] = 8
            self.config_state.update(FrigateConfig(**changed))
            payload2 = manager.get_or_generate("edge-a", self.config_state)
            manager.close()
            with self.assertRaises(DesiredStateClosedError):
                manager.get_desired_state("edge-a")

            reopened = DesiredStateManager(manager_path, clock=lambda: self.now[0])
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.get_desired_state("edge-a"), payload2)
            status = reopened.require_status("edge-a")
            self.assertEqual(status.desired_version, 2)
            self.assertEqual(status.applied_version, 1)
            self.assertEqual(status.convergence_state, ConvergenceState.PENDING)

            applier = EdgeDesiredStateApplier(
                "edge-a", edge_path, clock=lambda: self.now[0]
            )
            self.assertEqual(applier.applied_version, 0)
            initial_status = applier.status()
            self.assertEqual(initial_status.convergence_state, ConvergenceState.PENDING)
            applied_messages: list[dict] = []
            first_result = applier.apply(
                payload1,
                apply_callback=lambda state: applied_messages.append(state),
            )
            self.assertEqual(first_result.outcome, EdgeApplyOutcome.APPLIED)
            self.assertTrue(first_result.applied)
            self.assertEqual(first_result.applied_version, 1)
            self.assertEqual(len(applied_messages), 1)

            failing_calls: list[dict] = []

            def fail_callback(state: dict) -> None:
                failing_calls.append(state)
                raise RuntimeError("reload failed")

            failed = applier.apply(payload2, apply_callback=fail_callback)
            self.assertEqual(failed.outcome, EdgeApplyOutcome.APPLY_FAILED)
            self.assertFalse(failed.applied)
            self.assertEqual(failed.applied_version, 1)
            self.assertEqual(failed.error, "desired state apply failed: reload failed")
            self.assertEqual(len(failing_calls), 1)
            failed_status = applier.status()
            self.assertEqual(
                failed_status.convergence_state, ConvergenceState.APPLY_FAILED
            )
            self.assertEqual(failed_status.applied_version, 1)
            self.assertEqual(failed_status.config_version, 1)
            self.assertEqual(failed_status.error, failed.error)
            self.assertEqual(failed_status.last_rejected_version, 2)

            stale = applier.apply(payload1)
            self.assertEqual(stale.outcome, EdgeApplyOutcome.STALE_REJECTED)
            self.assertTrue(stale.stale)
            self.assertFalse(stale.applied)
            self.assertEqual(stale.applied_version, 1)
            stale_status = applier.status()
            self.assertEqual(stale_status.applied_version, 1)
            self.assertEqual(stale_status.config_version, 1)
            self.assertEqual(stale_status.last_rejected_version, 1)
            self.assertIn(
                "stale desired state version 1", stale_status.last_rejected_reason or ""
            )

            invalid_payload = copy.deepcopy(payload2)
            invalid_payload["cameras"] = "not-a-list"
            invalid = applier.apply(invalid_payload)
            self.assertEqual(invalid.outcome, EdgeApplyOutcome.CONFIG_REJECTED)
            self.assertFalse(invalid.applied)
            self.assertEqual(applier.applied_version, 1)
            self.assertEqual(
                applier.status().convergence_state, ConvergenceState.CONFIG_REJECTED
            )

            applied = applier.apply(payload2)
            self.assertEqual(applied.outcome, EdgeApplyOutcome.APPLIED)
            self.assertEqual(applied.applied_version, 2)
            final_status = applier.status()
            self.assertEqual(final_status.convergence_state, ConvergenceState.CONVERGED)
            self.assertEqual(final_status.config_version, 2)
            self.assertEqual(final_status.applied_version, 2)
            self.assertEqual(final_status.etag, payload2["etag"])
            self.assertIsNone(final_status.error)
            self.assertEqual(
                applier.report_payload(include_state=True),
                {"applied_version": 2, "state": "converged"},
            )
            applier.close()
            with self.assertRaises(DesiredStateClosedError):
                applier.status()

            restarted = EdgeDesiredStateApplier(
                "edge-a", edge_path, clock=lambda: self.now[0]
            )
            self.addCleanup(restarted.close)
            self.assertEqual(restarted.applied_version, 2)
            self.assertEqual(restarted.applied_state, payload2)
            self.assertEqual(
                restarted.status().convergence_state, ConvergenceState.CONVERGED
            )
            stale_after_restart = restarted.apply(payload1)
            self.assertEqual(
                stale_after_restart.outcome, EdgeApplyOutcome.STALE_REJECTED
            )
            self.assertEqual(restarted.applied_version, 2)

            with self.assertRaises(InvalidDesiredStateError):
                restarted.apply({"node_id": "edge-b", "desired_version": 3})
            with self.assertRaises(InvalidDesiredStateError):
                restarted.apply({"node_id": "edge-a", "desired_version": 0})
            with self.assertRaises(InvalidDesiredStateError):
                applier = EdgeDesiredStateApplier("edge a")
            with self.assertRaises(DesiredStateError):
                EdgeDesiredStateApplier("edge-a", clock="now")  # type: ignore[arg-type]

        with self.assertRaises(InvalidDesiredStateError):
            self.manager.acknowledge("edge-a", 1, now=-1.0)
        with self.assertRaises(DesiredStateError):
            DesiredStateManager(":memory:", clock="now")  # type: ignore[arg-type]
        with self.assertRaises(DesiredStateError):
            self.manager.get_or_generate("edge-a", object())


if __name__ == "__main__":
    unittest.main()
