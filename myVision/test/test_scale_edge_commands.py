"""Tests for the control-plane edge command broker."""

from __future__ import annotations

import asyncio
import threading
import time
import unittest
from typing import Any

from myVision.scale.edge_commands import (
    EdgeCommandBroker,
    EdgeCommandClosedError,
    InvalidEdgeCommandError,
)


class _LoopThread:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        self.loop.run_forever()

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=5.0)
        self.loop.close()


class _FakeWebSocket:
    def __init__(
        self,
        *,
        node_id: str,
        broker: EdgeCommandBroker | None = None,
        responder: Any = None,
        fail_send: bool = False,
    ) -> None:
        self.node_id = node_id
        self.broker = broker
        self.responder = responder
        self.fail_send = fail_send
        self.messages: list[dict[str, Any]] = []

    async def send_json(self, message: dict[str, Any]) -> None:
        if self.fail_send:
            raise RuntimeError("send failed")
        self.messages.append(message)
        if self.responder is not None:
            self.responder(self, message)


class TestEdgeCommandBroker(unittest.TestCase):
    def setUp(self) -> None:
        self._loop = _LoopThread()
        self.addCleanup(self._loop.close)
        self.broker = EdgeCommandBroker()
        self.addCleanup(self.broker.close)

    def _responder(self, websocket: _FakeWebSocket, message: dict[str, Any]) -> None:
        if message.get("type") != "command":
            return
        websocket.broker.handle_result(
            websocket.node_id,
            {
                "type": "command_result",
                "node_id": websocket.node_id,
                "command_id": message["command_id"],
                "name": message["name"],
                "status": "ok",
                "result": {"echo": message["payload"]},
                "error": None,
                "completed_at": time.time(),
            },
        )

    def test_send_and_wait_completes_matching_result(self) -> None:
        websocket = _FakeWebSocket(
            node_id="edge-1", broker=self.broker, responder=self._responder
        )
        self.broker.register("edge-1", websocket, loop=self._loop.loop)

        outcomes = self.broker.send_and_wait(
            ["edge-1"],
            "media_sync",
            {"reset": True, "media_types": ["all"]},
            timeout=2.0,
        )

        outcome = outcomes["edge-1"]
        self.assertEqual(outcome.status, "ok")
        self.assertIsNone(outcome.error)
        self.assertEqual(
            outcome.result, {"echo": {"reset": True, "media_types": ["all"]}}
        )
        self.assertEqual(len(websocket.messages), 1)
        sent = websocket.messages[0]
        self.assertEqual(sent["type"], "command")
        self.assertEqual(sent["name"], "media_sync")
        self.assertEqual(sent["command_id"], outcome.command_id)
        self.assertIsInstance(sent["issued_at"], float)

    def test_offline_node_returns_offline_without_send(self) -> None:
        websocket = _FakeWebSocket(node_id="edge-online", broker=self.broker)
        self.broker.register("edge-online", websocket, loop=self._loop.loop)

        outcomes = self.broker.send_and_wait(
            ["edge-offline"], "media_sync", {}, timeout=1.0
        )

        self.assertEqual(outcomes["edge-offline"].status, "offline")
        self.assertEqual(websocket.messages, [])

    def test_shared_deadline_times_out_and_ignores_late_result(self) -> None:
        sent_messages: list[dict[str, Any]] = []
        websocket = _FakeWebSocket(node_id="edge-slow", broker=self.broker)
        websocket.responder = lambda ws, message: sent_messages.append(message)
        self.broker.register("edge-slow", websocket, loop=self._loop.loop)

        started = time.monotonic()
        outcomes = self.broker.send_and_wait(
            ["edge-slow"], "media_sync", {"reset": True}, timeout=0.15
        )
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 2.0)
        outcome = outcomes["edge-slow"]
        self.assertEqual(outcome.status, "timeout")
        self.assertIsNotNone(outcome.error)
        self.assertEqual(len(websocket.messages), 1)
        command_id = outcome.command_id

        accepted = self.broker.handle_result(
            "edge-slow",
            {
                "type": "command_result",
                "node_id": "edge-slow",
                "command_id": command_id,
                "name": "media_sync",
                "status": "ok",
                "result": {"late": True},
                "error": None,
            },
        )
        self.assertFalse(accepted)

    def test_mismatched_or_unknown_results_are_ignored(self) -> None:
        received: list[dict[str, Any]] = []

        def hold(websocket: _FakeWebSocket, message: dict[str, Any]) -> None:
            received.append(message)

        websocket = _FakeWebSocket(node_id="edge-1", broker=self.broker)
        websocket.responder = hold
        self.broker.register("edge-1", websocket, loop=self._loop.loop)

        outcomes: dict[str, Any] = {}

        def run() -> None:
            outcomes.update(
                self.broker.send_and_wait(
                    ["edge-1"], "media_sync", {"reset": True}, timeout=2.0
                )
            )

        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic() + 2.0
        while not received and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(received), 1)
        command_id = received[0]["command_id"]

        wrong_name = self.broker.handle_result(
            "edge-1",
            {
                "command_id": command_id,
                "name": "other_command",
                "status": "ok",
                "result": {},
            },
        )
        wrong_node = self.broker.handle_result(
            "edge-2",
            {
                "command_id": command_id,
                "name": "media_sync",
                "status": "ok",
                "result": {},
            },
        )
        unknown = self.broker.handle_result(
            "edge-1",
            {
                "command_id": "missing",
                "name": "media_sync",
                "status": "ok",
                "result": {},
            },
        )
        self.assertFalse(wrong_name)
        self.assertFalse(wrong_node)
        self.assertFalse(unknown)

        self.assertTrue(
            self.broker.handle_result(
                "edge-1",
                {
                    "command_id": command_id,
                    "name": "media_sync",
                    "status": "error",
                    "result": {},
                    "error": "boom",
                },
            )
        )
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes["edge-1"].status, "error")
        self.assertEqual(outcomes["edge-1"].error, "boom")

    def test_unregister_fails_pending_with_offline(self) -> None:
        websocket = _FakeWebSocket(node_id="edge-1", broker=self.broker)
        generation = self.broker.register("edge-1", websocket, loop=self._loop.loop)
        outcomes: dict[str, Any] = {}

        def run() -> None:
            outcomes.update(
                self.broker.send_and_wait(["edge-1"], "media_sync", {}, timeout=5.0)
            )

        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic() + 2.0
        while not websocket.messages and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(websocket.messages), 1)
        self.assertTrue(
            self.broker.unregister("edge-1", websocket=websocket, generation=generation)
        )
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes["edge-1"].status, "offline")

    def test_send_failure_returns_offline(self) -> None:
        websocket = _FakeWebSocket(node_id="edge-1", broker=self.broker, fail_send=True)
        self.broker.register("edge-1", websocket, loop=self._loop.loop)

        outcomes = self.broker.send_and_wait(["edge-1"], "media_sync", {}, timeout=1.0)

        self.assertEqual(outcomes["edge-1"].status, "offline")
        self.assertIn("failed to send command", outcomes["edge-1"].error or "")

    def test_close_fails_pending_and_rejects_new_commands(self) -> None:
        websocket = _FakeWebSocket(node_id="edge-1", broker=self.broker)
        self.broker.register("edge-1", websocket, loop=self._loop.loop)
        outcomes: dict[str, Any] = {}

        def run() -> None:
            outcomes.update(
                self.broker.send_and_wait(["edge-1"], "media_sync", {}, timeout=5.0)
            )

        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic() + 2.0
        while not websocket.messages and time.monotonic() < deadline:
            time.sleep(0.01)
        self.broker.close()
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes["edge-1"].status, "offline")
        with self.assertRaises(EdgeCommandClosedError):
            self.broker.send_and_wait(["edge-1"], "media_sync", {}, timeout=1.0)

    def test_invalid_inputs_are_rejected(self) -> None:
        with self.assertRaises(InvalidEdgeCommandError):
            self.broker.send_and_wait([], "", {}, timeout=1.0)
        with self.assertRaises(InvalidEdgeCommandError):
            self.broker.send_and_wait(["edge-1"], "media_sync", {}, timeout=0)
        with self.assertRaises(InvalidEdgeCommandError):
            self.broker.register("", object(), loop=self._loop.loop)
        with self.assertRaises(InvalidEdgeCommandError):
            self.broker.register("edge-1", object(), loop=self._loop.loop)


if __name__ == "__main__":
    unittest.main()
