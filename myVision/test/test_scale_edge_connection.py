"""Integration tests for the outbound edge control-plane connection."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from myVision.scale.desired_state import EdgeDesiredStateApplier
from myVision.scale.edge_connection import (
    EdgeCommand,
    EdgeConnectionClosedError,
    EdgeControlPlaneClient,
    InvalidEdgeConnectionError,
)
from myVision.scale.edge_source import rewrite_desired_state_sources
from myVision.scale.local_state import LocalStateStore
from myVision.scale.node_registry import NodeCapabilities, NodeRegistration
from myVision.scale.reconciler import LocalReconciler


def _registration(node_id: str = "edge-a") -> NodeRegistration:
    return NodeRegistration(
        node_id=node_id,
        site_id="site-a",
        version="2.1.0",
        capabilities=NodeCapabilities(gpu=True, features=frozenset({"onvif"})),
    )


def _desired_state(node_id: str = "edge-a", version: int = 1) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "site_id": "site-a",
        "desired_version": version,
        "config_version": 2,
        "etag": f"etag-{version}",
        "node": {"version": "2.1.0"},
        "cameras": [
            {
                "camera_id": "front_door",
                "site_id": "site-a",
                "config": {"name": "Front Door"},
                "policies": {},
            }
        ],
        "camera_allocations": [
            {
                "camera_id": "front_door",
                "site_id": "site-a",
                "policies": {},
            }
        ],
    }


class TestEdgeConnectionIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_outbound_connection_registers_receives_state_and_commands(
        self,
    ) -> None:
        received: list[dict[str, Any]] = []
        report_event = asyncio.Event()
        result_event = asyncio.Event()
        heartbeat_event = asyncio.Event()

        async def server_handler(websocket: Any) -> None:
            try:
                raw = await websocket.recv()
                register = json.loads(raw)
                received.append(register)
                await websocket.send(
                    json.dumps(
                        {
                            "type": "registered",
                            "node_id": "edge-a",
                            "session_id": "session-1",
                        }
                    )
                )
                await websocket.send(
                    json.dumps(
                        {
                            "type": "desired_state",
                            "desired_state": _desired_state("edge-a", 1),
                        }
                    )
                )
                await websocket.send(
                    json.dumps(
                        {
                            "type": "command",
                            "command_id": "cmd-1",
                            "name": "restart_pipeline",
                            "payload": {"camera": "front_door"},
                            "issued_at": 100.0,
                        }
                    )
                )
                while True:
                    raw = await websocket.recv()
                    message = json.loads(raw)
                    received.append(message)
                    message_type = message.get("type")
                    if message_type == "desired_state_report":
                        report_event.set()
                    elif message_type == "command_result":
                        result_event.set()
                    elif message_type == "heartbeat":
                        heartbeat_event.set()
            except ConnectionClosed:
                return

        store = LocalStateStore(":memory:")
        applier = EdgeDesiredStateApplier("edge-a", ":memory:")
        reconciled: list[str] = []

        def add_camera(spec: Any) -> None:
            reconciled.append(spec.camera_id)

        reconciler = LocalReconciler("edge-a", state_store=store, add_camera=add_camera)
        commands: list[EdgeCommand] = []

        def handle_command(command: EdgeCommand) -> dict[str, Any]:
            commands.append(command)
            return {"accepted": True, "camera": command.payload.get("camera")}

        async with serve(server_handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            client = EdgeControlPlaneClient(
                f"ws://127.0.0.1:{port}/edge/connect",
                _registration(),
                applier=applier,
                reconciler=reconciler,
                command_handler=handle_command,
                heartbeat_interval=0.03,
                reconnect_initial_delay=0.02,
                reconnect_max_delay=0.05,
                connect_timeout=1.0,
            )
            try:
                client.start()
                await client.wait_connected(timeout=2.0)
                await asyncio.wait_for(report_event.wait(), 2.0)
                await asyncio.wait_for(result_event.wait(), 2.0)
                await asyncio.wait_for(heartbeat_event.wait(), 2.0)
                await asyncio.sleep(0.05)

                stats = client.stats
                self.assertTrue(stats.connected)
                self.assertTrue(stats.registered)
                self.assertEqual(stats.connection_attempts, 1)
                self.assertEqual(stats.reconnects, 0)
                self.assertEqual(stats.registrations_sent, 1)
                self.assertGreaterEqual(stats.heartbeats_sent, 1)
                self.assertEqual(stats.commands_received, 1)
                self.assertEqual(stats.commands_succeeded, 1)
                self.assertEqual(stats.commands_failed, 0)
                self.assertEqual(stats.desired_states_received, 1)
                self.assertEqual(stats.desired_states_applied, 1)
                self.assertEqual(stats.server_session_id, "session-1")
                self.assertIsNotNone(stats.last_heartbeat_at)
                self.assertIsNotNone(stats.last_message_at)

                self.assertEqual(applier.applied_version, 1)
                self.assertEqual(reconciled, ["front_door"])
                self.assertEqual(len(commands), 1)
                self.assertEqual(commands[0].command_id, "cmd-1")
                self.assertEqual(commands[0].name, "restart_pipeline")
                self.assertEqual(commands[0].payload, {"camera": "front_door"})
                self.assertEqual(commands[0].issued_at, 100.0)

                self.assertEqual(received[0]["type"], "register")
                self.assertEqual(received[0]["node_id"], "edge-a")
                self.assertEqual(received[0]["site_id"], "site-a")
                self.assertEqual(received[0]["version"], "2.1.0")
                self.assertTrue(received[0]["capabilities"]["gpu"])
                self.assertIn("onvif", received[0]["capabilities"]["features"])
                self.assertTrue(received[0]["request_desired_state"])

                reports = [
                    item
                    for item in received
                    if item.get("type") == "desired_state_report"
                ]
                self.assertEqual(len(reports), 1)
                self.assertEqual(reports[0]["node_id"], "edge-a")
                self.assertEqual(reports[0]["desired_version"], 1)
                self.assertEqual(reports[0]["applied_version"], 1)
                self.assertEqual(reports[0]["outcome"], "applied")
                self.assertEqual(reports[0]["state"], "converged")
                self.assertIsNone(reports[0]["error"])

                results = [
                    item for item in received if item.get("type") == "command_result"
                ]
                self.assertEqual(len(results), 1)
                self.assertEqual(results[0]["command_id"], "cmd-1")
                self.assertEqual(results[0]["name"], "restart_pipeline")
                self.assertEqual(results[0]["status"], "ok")
                self.assertEqual(
                    results[0]["result"],
                    {"accepted": True, "camera": "front_door"},
                )
                self.assertIsNone(results[0]["error"])
            finally:
                await client.stop()
                applier.close()
                store.close()

        self.assertTrue(client.closed)
        self.assertFalse(client.connected)

    async def test_reconnect_reregisters_and_handles_command_error_and_duplicate(
        self,
    ) -> None:
        registrations: list[dict[str, Any]] = []
        results: list[dict[str, Any]] = []
        result_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        handler_calls: list[str] = []

        async def server_handler(websocket: Any) -> None:
            connection_number = len(registrations) + 1
            try:
                raw = await websocket.recv()
                register = json.loads(raw)
                registrations.append(register)
                await websocket.send(
                    json.dumps(
                        {
                            "type": "registered",
                            "node_id": "edge-a",
                            "session_id": f"session-{connection_number}",
                        }
                    )
                )
                if connection_number == 1:
                    await websocket.send(
                        json.dumps(
                            {
                                "type": "command",
                                "command_id": "cmd-fail",
                                "name": "boom",
                                "payload": {},
                            }
                        )
                    )
                    while True:
                        raw = await websocket.recv()
                        message = json.loads(raw)
                        if message.get("type") == "command_result":
                            results.append(message)
                            await result_queue.put(message)
                            await websocket.close()
                            return
                else:
                    await websocket.send(
                        json.dumps(
                            {
                                "type": "command",
                                "command_id": "cmd-ok",
                                "name": "status",
                                "payload": {"detail": True},
                            }
                        )
                    )
                    await websocket.send(
                        json.dumps(
                            {
                                "type": "command",
                                "command_id": "cmd-ok",
                                "name": "status",
                                "payload": {"detail": True},
                            }
                        )
                    )
                    while True:
                        raw = await websocket.recv()
                        message = json.loads(raw)
                        if message.get("type") == "command_result":
                            results.append(message)
                            await result_queue.put(message)
                            if (
                                len(
                                    [
                                        item
                                        for item in results
                                        if item.get("command_id") == "cmd-ok"
                                    ]
                                )
                                >= 2
                            ):
                                return
            except ConnectionClosed:
                return

        def handle_command(command: EdgeCommand) -> dict[str, Any]:
            handler_calls.append(command.command_id)
            if command.name == "boom":
                raise RuntimeError("command failed")
            return {"healthy": True}

        async with serve(server_handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            client = EdgeControlPlaneClient(
                f"ws://127.0.0.1:{port}/edge/connect",
                _registration(),
                command_handler=handle_command,
                heartbeat_interval=0.05,
                reconnect_initial_delay=0.02,
                reconnect_max_delay=0.04,
                connect_timeout=1.0,
            )
            try:
                client.start()
                await client.wait_connected(timeout=2.0)
                first = await asyncio.wait_for(result_queue.get(), 2.0)
                self.assertEqual(first["command_id"], "cmd-fail")
                self.assertEqual(first["status"], "error")
                self.assertEqual(first["error"], "command failed")
                self.assertEqual(first["result"], {})

                wait_for_reconnect = asyncio.Event()
                deadline = asyncio.get_running_loop().time() + 2.0
                while client.stats.registrations_sent < 2:
                    if asyncio.get_running_loop().time() > deadline:
                        self.fail("edge client did not reconnect and re-register")
                    await asyncio.sleep(0.01)
                wait_for_reconnect.set()

                ok_results: list[dict[str, Any]] = []
                while len(ok_results) < 2:
                    message = await asyncio.wait_for(result_queue.get(), 2.0)
                    if message.get("command_id") == "cmd-ok":
                        ok_results.append(message)
                for message in ok_results:
                    self.assertEqual(message["status"], "ok")
                    self.assertEqual(message["result"], {"healthy": True})
                    self.assertIsNone(message["error"])

                self.assertEqual(handler_calls, ["cmd-fail", "cmd-ok"])
                self.assertGreaterEqual(client.stats.connection_attempts, 2)
                self.assertEqual(client.stats.reconnects, 1)
                self.assertEqual(client.stats.registrations_sent, 2)
                self.assertEqual(client.stats.commands_received, 3)
                self.assertEqual(client.stats.commands_failed, 1)
                self.assertEqual(client.stats.commands_succeeded, 1)
                self.assertEqual(client.stats.server_session_id, "session-2")
                self.assertEqual(len(registrations), 2)
                self.assertEqual(registrations[0]["node_id"], "edge-a")
                self.assertEqual(registrations[1]["node_id"], "edge-a")
            finally:
                await client.stop()

        self.assertFalse(client.running)
        self.assertTrue(client.closed)

    async def test_desired_state_handler_and_ping_pong(self) -> None:
        received: list[dict[str, Any]] = []
        report_event = asyncio.Event()
        pong_event = asyncio.Event()

        async def handler(websocket: Any) -> None:
            try:
                await websocket.recv()
                await websocket.send(
                    json.dumps({"type": "registered", "node_id": "edge-a"})
                )
                await websocket.send(
                    json.dumps(
                        {
                            "type": "desired_state",
                            "desired_state": _desired_state("edge-a", 3),
                        }
                    )
                )
                await websocket.send(json.dumps({"type": "ping", "echo": "abc"}))
                while True:
                    raw = await websocket.recv()
                    message = json.loads(raw)
                    received.append(message)
                    if message.get("type") == "desired_state_report":
                        report_event.set()
                    elif message.get("type") == "pong":
                        pong_event.set()
            except ConnectionClosed:
                return

        seen: list[dict[str, Any]] = []

        async def desired_state_handler(payload: dict[str, Any]) -> dict[str, Any]:
            seen.append(payload)
            return {"loaded": len(payload.get("cameras", []))}

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            client = EdgeControlPlaneClient(
                f"http://127.0.0.1:{port}/edge/connect",
                _registration(),
                desired_state_handler=desired_state_handler,
                heartbeat_interval=0.2,
                reconnect_initial_delay=0.02,
                connect_timeout=1.0,
            )
            try:
                client.start()
                await client.wait_connected(timeout=2.0)
                await asyncio.wait_for(report_event.wait(), 2.0)
                await asyncio.wait_for(pong_event.wait(), 2.0)

                self.assertEqual(len(seen), 1)
                self.assertEqual(seen[0]["desired_version"], 3)
                report = next(
                    item
                    for item in received
                    if item.get("type") == "desired_state_report"
                )
                self.assertEqual(report["desired_version"], 3)
                self.assertEqual(report["applied_version"], 3)
                self.assertEqual(report["outcome"], "applied")
                self.assertEqual(report["state"], "converged")
                self.assertEqual(report["result"], {"loaded": 1})
                self.assertIn(
                    {"type": "pong", "echo": "abc"},
                    received,
                )
                self.assertEqual(client.stats.desired_states_applied, 1)
                self.assertEqual(client.applied_desired_version, 3)
                self.assertEqual(client.latest_desired_state["node_id"], "edge-a")
            finally:
                await client.stop()

    async def test_desired_state_transform_rewrites_loopback_sources(self) -> None:
        received: list[dict[str, Any]] = []
        report_event = asyncio.Event()
        server_payload = _desired_state("edge-a", 2)
        server_payload["cameras"][0]["config"] = {
            "name": "Front Door",
            "ffmpeg": {
                "inputs": [
                    {
                        "path": "rtsp://127.0.0.1:8554/webcam",
                        "roles": ["detect", "record"],
                    }
                ]
            },
        }

        async def handler(websocket: Any) -> None:
            try:
                await websocket.recv()
                await websocket.send(
                    json.dumps({"type": "registered", "node_id": "edge-a"})
                )
                await websocket.send(
                    json.dumps(
                        {"type": "desired_state", "desired_state": server_payload}
                    )
                )
                while True:
                    raw = await websocket.recv()
                    message = json.loads(raw)
                    received.append(message)
                    if message.get("type") == "desired_state_report":
                        report_event.set()
            except ConnectionClosed:
                return

        store = LocalStateStore(":memory:")
        applier = EdgeDesiredStateApplier("edge-a", ":memory:")
        reconciled: list[str] = []
        reconciler = LocalReconciler(
            "edge-a",
            state_store=store,
            add_camera=lambda spec: reconciled.append(spec.camera_id),
        )
        transformed_payloads: list[dict[str, Any]] = []

        def transform(payload: dict[str, Any]) -> dict[str, Any]:
            transformed = rewrite_desired_state_sources(
                payload,
                "ws://192.168.1.19:5001/edge/connect",
            )
            transformed_payloads.append(transformed)
            return transformed

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            client = EdgeControlPlaneClient(
                f"ws://127.0.0.1:{port}/edge/connect",
                _registration(),
                applier=applier,
                reconciler=reconciler,
                desired_state_transform=transform,
                heartbeat_interval=0.2,
                reconnect_initial_delay=0.02,
                connect_timeout=1.0,
            )
            try:
                client.start()
                await client.wait_connected(timeout=2.0)
                await asyncio.wait_for(report_event.wait(), 2.0)

                self.assertEqual(applier.applied_version, 2)
                self.assertEqual(reconciled, ["front_door"])
                self.assertEqual(len(transformed_payloads), 1)
                self.assertEqual(
                    transformed_payloads[0]["cameras"][0]["config"]["ffmpeg"]["inputs"][
                        0
                    ]["path"],
                    "rtsp://192.168.1.19:8554/webcam",
                )
                self.assertEqual(
                    server_payload["cameras"][0]["config"]["ffmpeg"]["inputs"][0][
                        "path"
                    ],
                    "rtsp://127.0.0.1:8554/webcam",
                )
                latest = client.latest_desired_state
                assert latest is not None
                self.assertEqual(
                    latest["cameras"][0]["config"]["ffmpeg"]["inputs"][0]["path"],
                    "rtsp://192.168.1.19:8554/webcam",
                )
                report = next(
                    item
                    for item in received
                    if item.get("type") == "desired_state_report"
                )
                self.assertEqual(report["outcome"], "applied")
                self.assertEqual(report["state"], "converged")
            finally:
                await client.stop()
                applier.close()
                store.close()

    async def test_desired_state_transform_failure_reports_config_rejected(
        self,
    ) -> None:
        received: list[dict[str, Any]] = []
        report_event = asyncio.Event()

        async def handler(websocket: Any) -> None:
            try:
                await websocket.recv()
                await websocket.send(
                    json.dumps({"type": "registered", "node_id": "edge-a"})
                )
                await websocket.send(
                    json.dumps(
                        {
                            "type": "desired_state",
                            "desired_state": _desired_state("edge-a", 1),
                        }
                    )
                )
                while True:
                    raw = await websocket.recv()
                    message = json.loads(raw)
                    received.append(message)
                    if message.get("type") == "desired_state_report":
                        report_event.set()
            except ConnectionClosed:
                return

        def broken_transform(_payload: dict[str, Any]) -> dict[str, Any]:
            raise ValueError("bad transform")

        applier = EdgeDesiredStateApplier("edge-a", ":memory:")
        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            client = EdgeControlPlaneClient(
                f"ws://127.0.0.1:{port}/edge/connect",
                _registration(),
                applier=applier,
                desired_state_transform=broken_transform,
                heartbeat_interval=0.2,
                reconnect_initial_delay=0.02,
                connect_timeout=1.0,
            )
            try:
                client.start()
                await client.wait_connected(timeout=2.0)
                await asyncio.wait_for(report_event.wait(), 2.0)

                report = next(
                    item
                    for item in received
                    if item.get("type") == "desired_state_report"
                )
                self.assertEqual(report["desired_version"], 1)
                self.assertEqual(report["outcome"], "config_rejected")
                self.assertEqual(report["state"], "config_rejected")
                self.assertEqual(report["error"], "bad transform")
                self.assertIsNone(report["applied_version"])
                self.assertEqual(client.stats.desired_states_applied, 0)
                self.assertIsNone(client.latest_desired_state)
                self.assertEqual(applier.applied_version, 0)
            finally:
                await client.stop()
                applier.close()

    async def test_validation_and_closed_state(self) -> None:
        registration = _registration()
        with self.assertRaises(InvalidEdgeConnectionError):
            EdgeControlPlaneClient("", registration)
        with self.assertRaises(InvalidEdgeConnectionError):
            EdgeControlPlaneClient("ftp://example.com/edge", registration)
        with self.assertRaises(InvalidEdgeConnectionError):
            EdgeControlPlaneClient("ws://example.com/edge", "edge-a")  # type: ignore[arg-type]
        with self.assertRaises(InvalidEdgeConnectionError):
            EdgeControlPlaneClient(
                "ws://example.com/edge",
                registration,
                heartbeat_interval=0,
            )
        with self.assertRaises(InvalidEdgeConnectionError):
            EdgeControlPlaneClient(
                "ws://example.com/edge",
                registration,
                reconnect_initial_delay=2.0,
                reconnect_max_delay=1.0,
            )
        with self.assertRaises(InvalidEdgeConnectionError):
            EdgeControlPlaneClient(
                "ws://example.com/edge",
                registration,
                headers={"Bad Header": "value"},
            )
        with self.assertRaises(InvalidEdgeConnectionError):
            EdgeControlPlaneClient(
                "ws://example.com/edge",
                registration,
                applier=EdgeDesiredStateApplier("other-node", ":memory:"),
            )
        with self.assertRaises(InvalidEdgeConnectionError):
            EdgeControlPlaneClient(
                "ws://example.com/edge",
                registration,
                desired_state_transform=123,  # type: ignore[arg-type]
            )

        client = EdgeControlPlaneClient("ws://example.com/edge", registration)
        client.close()
        self.assertTrue(client.closed)
        await client.stop()
        with self.assertRaises(EdgeConnectionClosedError):
            client.start()
        with self.assertRaises(EdgeConnectionClosedError):
            await client.send_message({"type": "test"})


if __name__ == "__main__":
    unittest.main()
