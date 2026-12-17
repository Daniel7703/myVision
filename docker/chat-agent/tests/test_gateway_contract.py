"""Contract tests for the gateway, driven by a fake agent driver."""

import asyncio
import json
import unittest
from collections.abc import AsyncIterator
from typing import Any

from chat_harness import contract as c
from chat_harness.config import GatewaySettings
from chat_harness.gateway import HEALTH_PATH, RUNS_PATH, create_app
from chat_harness.runs import RunError
from fastapi.testclient import TestClient

TOKEN = "run-token-secret"


def payload(**overrides: Any) -> dict[str, Any]:
    """Return a valid run request, with the given fields replaced."""
    body: dict[str, Any] = {
        "run_id": "run-1",
        "conversation_id": "conv-1",
        "agent": "react",
        "mode": "readonly",
        "mcp_url": "http://frigate:5002/mcp",
        "run_token": TOKEN,
        "system_prompt": "You are Frigate.",
        "messages": [{"role": "user", "content": "hello"}],
    }
    body.update(overrides)
    return body


class FakeDriver:
    """An agent driver whose event streams the tests script."""

    def __init__(self, *, ready: bool = True, reason: str | None = None) -> None:
        self.ready = ready
        self.reason = reason
        self.instances = (
            "react:readonly",
            "react:full",
            "deep:readonly",
            "deep:full",
        )
        self.started: list[c.CreateRunRequest] = []
        self.resumed: list[tuple[str, dict[str, bool]]] = []
        self.cancelled: list[str] = []
        self.closed = False
        self.start_events: list[dict[str, Any]] = []
        self.resume_events: list[dict[str, Any]] = []
        self.start_error: Exception | None = None
        self.check_error: Exception | None = None
        self.probe_error: Exception | None = None
        self.probed: list[tuple[c.ModelConfig, c.RuntimeConfig | None]] = []
        self.hold = False

    async def probe_model(
        self,
        model: c.ModelConfig,
        runtime: c.RuntimeConfig | None,
    ) -> dict[str, Any]:
        self.probed.append((model, runtime))

        if self.probe_error is not None:
            raise self.probe_error

        return {"success": True, "model": model.model, "latency_ms": 1.0}

    def start(self, request: c.CreateRunRequest) -> AsyncIterator[dict[str, Any]]:
        self.started.append(request)

        if self.start_error is not None:
            raise self.start_error

        return self._stream(self.start_events)

    def resume(
        self, run_id: str, decisions: dict[str, bool]
    ) -> AsyncIterator[dict[str, Any]]:
        self.resumed.append((run_id, decisions))
        return self._stream(self.resume_events)

    async def cancel(self, run_id: str) -> None:
        self.cancelled.append(run_id)

    async def aclose(self) -> None:
        self.closed = True

    def check(self, request: c.CreateRunRequest) -> None:
        if self.check_error is not None:
            raise self.check_error

    async def _stream(
        self, events: list[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        for event in events:
            yield event

        if self.hold:
            # stands in for an agent that is still working
            await asyncio.Event().wait()


class GatewayTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.driver = FakeDriver()
        self.settings = GatewaySettings(model_name="fake-model")
        self.app = create_app(settings=self.settings, driver=self.driver)

    def client(self) -> TestClient:
        return TestClient(self.app)

    def create(self, client: TestClient, **overrides: Any):
        return client.post(RUNS_PATH, json=payload(**overrides))

    def events(self, client: TestClient, run_id: str, after: int = 0) -> list[dict]:
        response = client.get(f"{RUNS_PATH}/{run_id}/events", params={"after": after})
        self.assertEqual(response.status_code, 200, response.text)
        return [json.loads(line) for line in response.text.splitlines() if line.strip()]

    def types(self, events: list[dict]) -> list[str]:
        return [event["type"] for event in events]


class TestHealth(GatewayTestCase):
    def test_ready_when_the_driver_is_ready(self):
        with self.client() as client:
            response = client.get(HEALTH_PATH)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "ready")
        self.assertEqual(
            body["instances"],
            ["react:readonly", "react:full", "deep:readonly", "deep:full"],
        )
        self.assertEqual(body["model"], "fake-model")

    def test_not_ready_when_the_driver_is_not(self):
        self.driver.ready = False
        self.driver.reason = "the model is not configured"

        with self.client() as client:
            response = client.get(HEALTH_PATH)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["reason"], "the model is not configured")

    def test_not_ready_when_the_harness_failed_to_build(self):
        with self.client() as client:
            client.app.state.manager = None
            client.app.state.driver = None
            client.app.state.driver_error = "no model"

            health = client.get(HEALTH_PATH)
            created = self.create(client)
            events = client.get(f"{RUNS_PATH}/run-1/events")

        self.assertEqual(health.status_code, 503)
        self.assertEqual(health.json()["reason"], "no model")
        self.assertEqual(created.status_code, 503)
        self.assertEqual(created.json()["error"]["code"], "not_ready")
        self.assertEqual(events.status_code, 503)


class TestRunLifecycle(GatewayTestCase):
    def test_run_streams_events_and_ends(self):
        self.driver.start_events = [
            c.block_start("b1", "thought", title="Thinking"),
            c.block_delta("b1", "hmm"),
            c.block_end("b1"),
            c.content_delta("Hi "),
            c.content_delta("there"),
            c.stats({"total_tokens": 12}),
            c.run_terminal(c.COMPLETED, reason="answered"),
        ]

        with self.client() as client:
            created = self.create(client)
            events = self.events(client, "run-1")
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(created.status_code, 201)
        self.assertIn(created.json()["status"], (c.RUNNING, c.COMPLETED))
        self.assertEqual(
            self.types(events),
            [
                c.RUN_STARTED,
                c.BLOCK_START,
                c.BLOCK_DELTA,
                c.BLOCK_END,
                c.CONTENT_DELTA,
                c.CONTENT_DELTA,
                c.STATS,
                c.RUN_TERMINAL,
            ],
        )
        self.assertEqual([event["seq"] for event in events], list(range(1, 9)))
        self.assertEqual(
            "".join(
                event["delta"] for event in events if event["type"] == c.CONTENT_DELTA
            ),
            "Hi there",
        )
        self.assertEqual(events[-1]["status"], c.COMPLETED)
        self.assertEqual(events[-1]["reason"], "answered")
        self.assertEqual(summary["status"], c.COMPLETED)
        self.assertEqual(summary["last_seq"], 8)

    def test_the_request_reaches_the_driver(self):
        with self.client() as client:
            self.create(client, agent="deep", mode="full")
            self.events(client, "run-1")

        self.assertEqual(len(self.driver.started), 1)
        request = self.driver.started[0]
        self.assertEqual(request.agent, "deep")
        self.assertEqual(request.mode, "full")
        self.assertEqual(request.mcp_url, "http://frigate:5002/mcp")
        self.assertEqual(request.run_token, TOKEN)
        self.assertEqual(request.messages[0].content, "hello")


    def test_multimodal_messages_reach_the_driver(self):
        content = [
            {"type": "text", "text": "what is this?"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abc"},
            },
        ]

        with self.client() as client:
            self.create(
                client,
                messages=[{"role": "user", "content": content}],
            )
            self.events(client, "run-1")

        self.assertEqual(len(self.driver.started), 1)
        self.assertEqual(self.driver.started[0].messages[0].content, content)

    def test_the_run_token_is_never_echoed(self):
        self.driver.start_events = [c.run_terminal(c.COMPLETED)]

        with self.client() as client:
            created = self.create(client)
            self.events(client, "run-1")
            summary = client.get(f"{RUNS_PATH}/run-1")
            events = client.get(f"{RUNS_PATH}/run-1/events")

        for response in (created, summary, events):
            self.assertNotIn(TOKEN, response.text)

    def test_a_duplicate_run_id_is_rejected(self):
        self.driver.start_events = [c.run_terminal(c.COMPLETED)]

        with self.client() as client:
            self.assertEqual(self.create(client).status_code, 201)
            duplicate = self.create(client)

        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json()["error"]["code"], "run_exists")

    def test_an_unknown_run_is_not_found(self):
        with self.client() as client:
            for response in (
                client.get(f"{RUNS_PATH}/nope"),
                client.get(f"{RUNS_PATH}/nope/events"),
                client.post(
                    f"{RUNS_PATH}/nope/resume",
                    json={"decisions": [{"call_id": "call-1", "decision": "approve"}]},
                ),
                client.post(f"{RUNS_PATH}/nope/cancel"),
            ):
                with self.subTest(url=response.request.url.path):
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.json()["error"]["code"], "run_not_found")

    def test_an_invalid_request_is_rejected(self):
        body = payload()
        body["run_id"] = ""

        with self.client() as client:
            response = client.post(RUNS_PATH, json=body)

        self.assertEqual(response.status_code, 422)

    def test_a_run_without_tools_is_accepted(self):
        body = payload()
        del body["mcp_url"]
        del body["run_token"]

        with self.client() as client:
            created = client.post(RUNS_PATH, json=body)
            self.events(client, "run-1")

        self.assertEqual(created.status_code, 201)
        self.assertIsNone(self.driver.started[0].mcp_url)
        self.assertIsNone(self.driver.started[0].run_token)

    def test_a_driver_error_fails_the_run(self):
        self.driver.start_error = RuntimeError("the model refused the request")

        with self.client() as client:
            self.create(client)
            events = self.events(client, "run-1")
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(events[-1]["type"], c.RUN_TERMINAL)
        self.assertEqual(events[-1]["status"], c.FAILED)
        self.assertIn("the model refused the request", events[-1]["error"])
        self.assertEqual(summary["status"], c.FAILED)

    def test_a_stream_without_a_terminal_event_fails_the_run(self):
        self.driver.start_events = [c.content_delta("partial")]

        with self.client() as client:
            self.create(client)
            events = self.events(client, "run-1")

        self.assertEqual(events[-1]["status"], c.FAILED)
        self.assertIn("without a terminal event", events[-1]["error"])

    def test_an_unknown_terminal_status_fails_the_run(self):
        self.driver.start_events = [c.run_terminal("paused-ish")]

        with self.client() as client:
            self.create(client)
            events = self.events(client, "run-1")

        self.assertEqual(events[-1]["status"], c.FAILED)
        self.assertIn("unknown end state", events[-1]["error"])

    def test_shutdown_closes_the_driver(self):
        with self.client() as client:
            self.create(client)
            self.events(client, "run-1")

        self.assertTrue(self.driver.closed)


class TestApprovalPauseAndResume(GatewayTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.driver.start_events = [
            c.content_delta("checking"),
            c.approval_required(
                "call-1",
                "mcp_frigate_set_camera_state",
                {"camera": "front", "state": "on"},
            ),
        ]
        self.driver.resume_events = [
            c.content_delta("done"),
            c.run_terminal(c.COMPLETED, reason="answered"),
        ]

    def resume(self, client: TestClient, *decisions: tuple[str, str]):
        return client.post(
            f"{RUNS_PATH}/run-1/resume",
            json={
                "decisions": [
                    {"call_id": call_id, "decision": decision}
                    for call_id, decision in decisions
                ]
            },
        )

    def test_a_write_tool_pauses_the_run_and_ends_the_stream(self):
        with self.client() as client:
            self.create(client, mode="full")
            events = self.events(client, "run-1")
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(
            self.types(events),
            [c.RUN_STARTED, c.CONTENT_DELTA, c.APPROVAL_REQUIRED, c.RUN_STATUS],
        )
        self.assertEqual(events[-1]["status"], c.AWAITING_APPROVAL)
        self.assertEqual(events[-1]["call_ids"], ["call-1"])
        self.assertEqual(events[2]["tool"], "mcp_frigate_set_camera_state")
        self.assertEqual(summary["status"], c.AWAITING_APPROVAL)
        self.assertEqual(
            summary["pending"],
            [
                {
                    "call_id": "call-1",
                    "tool": "mcp_frigate_set_camera_state",
                    "arguments": {"camera": "front", "state": "on"},
                }
            ],
        )

    def test_resume_continues_the_run_from_the_last_event(self):
        with self.client() as client:
            self.create(client, mode="full")
            before = self.events(client, "run-1")
            resumed = self.resume(client, ("call-1", "approve"))
            after = self.events(client, "run-1", after=before[-1]["seq"])
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(resumed.status_code, 202)
        self.assertIn(resumed.json()["status"], (c.RUNNING, c.COMPLETED))
        self.assertEqual(
            self.types(after), [c.RUN_STATUS, c.CONTENT_DELTA, c.RUN_TERMINAL]
        )
        self.assertEqual(
            after[0]["decisions"], [{"call_id": "call-1", "decision": "approve"}]
        )
        self.assertEqual(after[-1]["status"], c.COMPLETED)
        self.assertEqual(self.driver.resumed, [("run-1", {"call-1": True})])
        self.assertEqual(summary["status"], c.COMPLETED)
        self.assertEqual(summary["pending"], [])

    def test_a_denial_is_forwarded_to_the_driver(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            self.resume(client, ("call-1", "deny"))
            self.events(client, "run-1", after=4)

        self.assertEqual(self.driver.resumed, [("run-1", {"call-1": False})])

    def test_a_wrong_call_id_is_rejected(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            response = self.resume(client, ("call-2", "approve"))
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "call_not_pending")
        self.assertIn("call-1", response.json()["error"]["message"])
        self.assertEqual(summary["status"], c.AWAITING_APPROVAL)
        self.assertEqual(self.driver.resumed, [])

    def test_resuming_a_running_run_is_rejected(self):
        self.driver.start_events = [c.run_terminal(c.COMPLETED)]

        with self.client() as client:
            self.create(client)
            self.events(client, "run-1")
            response = self.resume(client, ("call-1", "approve"))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "run_not_paused")

    def test_an_unknown_decision_is_rejected(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            response = self.resume(client, ("call-1", "maybe"))

        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.driver.resumed, [])

    def test_no_decision_is_rejected(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            response = client.post(f"{RUNS_PATH}/run-1/resume", json={"decisions": []})

        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.driver.resumed, [])

    def test_events_after_a_cursor_replay_only_new_events(self):
        with self.client() as client:
            self.create(client, mode="full")
            everything = self.events(client, "run-1")
            tail = self.events(client, "run-1", after=2)

        self.assertEqual([event["seq"] for event in tail], [3, 4])
        self.assertEqual(tail, everything[2:])


class TestAbandonedPause(GatewayTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.driver.start_events = [
            c.approval_required("call-1", "mcp_frigate_create_export", {}),
        ]

    def test_a_new_run_replaces_the_paused_run_of_the_same_instance(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            created = self.create(client, run_id="run-2", mode="full")
            events = self.events(client, "run-2")
            old = client.get(f"{RUNS_PATH}/run-1").json()
            cancelled = list(self.driver.cancelled)
            started = [request.run_id for request in self.driver.started]

        self.assertEqual(created.status_code, 201)
        self.assertEqual(cancelled, ["run-1"])
        self.assertEqual(old["status"], c.CANCELLED)
        self.assertEqual(events[0]["type"], c.RUN_STARTED)
        self.assertEqual(started, ["run-1", "run-2"])

    def test_a_new_run_leaves_a_pause_on_another_instance_alone(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            self.create(client, run_id="run-2", agent="deep", mode="full")
            old = client.get(f"{RUNS_PATH}/run-1").json()
            cancelled = list(self.driver.cancelled)

        self.assertEqual(cancelled, [])
        self.assertEqual(old["status"], c.AWAITING_APPROVAL)


class TestSeveralApprovalsInOneRound(GatewayTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.driver.start_events = [
            c.approval_required("call-1", "mcp_frigate_set_camera_state", {}),
            c.approval_required("call-2", "mcp_frigate_create_export", {}),
        ]
        self.driver.resume_events = [c.run_terminal(c.COMPLETED)]

    def resume(self, client: TestClient, *decisions: tuple[str, str]):
        return client.post(
            f"{RUNS_PATH}/run-1/resume",
            json={
                "decisions": [
                    {"call_id": call_id, "decision": decision}
                    for call_id, decision in decisions
                ]
            },
        )

    def test_every_pending_call_is_reported(self):
        with self.client() as client:
            self.create(client, mode="full")
            events = self.events(client, "run-1")
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(events[-1]["status"], c.AWAITING_APPROVAL)
        self.assertEqual(events[-1]["call_ids"], ["call-1", "call-2"])
        self.assertEqual(
            [approval["call_id"] for approval in summary["pending"]],
            ["call-1", "call-2"],
        )

    def test_all_decisions_reach_the_driver_in_one_resume(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            resumed = self.resume(client, ("call-1", "approve"), ("call-2", "deny"))
            self.events(client, "run-1", after=4)

        self.assertEqual(resumed.status_code, 202)
        self.assertEqual(
            self.driver.resumed, [("run-1", {"call-1": True, "call-2": False})]
        )

    def test_a_missing_decision_is_rejected(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            response = self.resume(client, ("call-1", "approve"))
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "call_not_pending")
        self.assertEqual(summary["status"], c.AWAITING_APPROVAL)
        self.assertEqual(self.driver.resumed, [])

    def test_an_extra_decision_is_rejected(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            response = self.resume(
                client,
                ("call-1", "approve"),
                ("call-2", "approve"),
                ("call-3", "approve"),
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "call_not_pending")
        self.assertEqual(self.driver.resumed, [])

    def test_a_repeated_decision_is_rejected(self):
        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            response = self.resume(
                client,
                ("call-1", "approve"),
                ("call-1", "deny"),
                ("call-2", "approve"),
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "duplicate_decision")
        self.assertEqual(self.driver.resumed, [])


class TestDriverRefusal(GatewayTestCase):
    def test_a_busy_agent_refuses_the_run_before_it_exists(self):
        self.driver.check_error = RunError(
            503,
            "instance_busy",
            "The react:readonly agent is serving another run.",
        )

        with self.client() as client:
            refused = self.create(client)
            summary = client.get(f"{RUNS_PATH}/run-1")
            events = client.get(f"{RUNS_PATH}/run-1/events")

        self.assertEqual(refused.status_code, 503)
        self.assertEqual(refused.json()["error"]["code"], "instance_busy")
        self.assertEqual(self.driver.started, [])
        self.assertEqual(summary.status_code, 404)
        self.assertEqual(events.status_code, 404)


class TestCancel(GatewayTestCase):
    def test_cancelling_a_running_run_ends_it(self):
        self.driver.hold = True
        self.driver.start_events = [c.content_delta("working")]

        with self.client() as client:
            self.create(client)
            cancelled = client.post(f"{RUNS_PATH}/run-1/cancel")
            events = self.events(client, "run-1")
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(cancelled.status_code, 202)
        self.assertEqual(cancelled.json()["status"], c.CANCELLED)
        self.assertEqual(self.driver.cancelled, ["run-1"])
        self.assertEqual(events[-1]["type"], c.RUN_TERMINAL)
        self.assertEqual(events[-1]["status"], c.CANCELLED)
        self.assertEqual(summary["status"], c.CANCELLED)
        self.assertEqual(summary["reason"], "cancelled by the client")

    def test_cancelling_a_paused_run_clears_the_approval(self):
        self.driver.start_events = [
            c.approval_required("call-1", "mcp_frigate_create_export", {})
        ]

        with self.client() as client:
            self.create(client, mode="full")
            self.events(client, "run-1")
            cancelled = client.post(f"{RUNS_PATH}/run-1/cancel")
            resumed = client.post(
                f"{RUNS_PATH}/run-1/resume",
                json={"decisions": [{"call_id": "call-1", "decision": "approve"}]},
            )
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(cancelled.status_code, 202)
        self.assertEqual(summary["pending"], [])
        self.assertEqual(summary["status"], c.CANCELLED)
        self.assertEqual(resumed.status_code, 409)
        self.assertEqual(resumed.json()["error"]["code"], "run_cancelled")
        self.assertEqual(self.driver.resumed, [])
        self.assertEqual(self.driver.cancelled, ["run-1"])

    def test_cancelling_a_finished_run_changes_nothing(self):
        self.driver.start_events = [c.run_terminal(c.COMPLETED, reason="answered")]

        with self.client() as client:
            self.create(client)
            self.events(client, "run-1")
            cancelled = client.post(f"{RUNS_PATH}/run-1/cancel")
            summary = client.get(f"{RUNS_PATH}/run-1").json()

        self.assertEqual(cancelled.status_code, 202)
        self.assertEqual(summary["status"], c.COMPLETED)
        self.assertEqual(summary["reason"], "answered")
        self.assertEqual(self.driver.cancelled, [])


class TestCapacity(GatewayTestCase):
    def test_a_full_gateway_refuses_a_new_run(self):
        app = create_app(
            settings=GatewaySettings(model_name="fake-model", max_runs=1),
            driver=self.driver,
        )
        self.driver.start_events = [
            c.approval_required("call-1", "mcp_frigate_create_export", {})
        ]

        with TestClient(app) as client:
            self.assertEqual(self.create(client).status_code, 201)
            self.events(client, "run-1")
            second = self.create(client, run_id="run-2")

        self.assertEqual(second.status_code, 503)
        self.assertEqual(second.json()["error"]["code"], "too_many_runs")

    def test_a_finished_run_makes_room(self):
        app = create_app(
            settings=GatewaySettings(model_name="fake-model", max_runs=1),
            driver=self.driver,
        )
        self.driver.start_events = [c.run_terminal(c.COMPLETED)]

        with TestClient(app) as client:
            self.assertEqual(self.create(client).status_code, 201)
            self.events(client, "run-1")
            second = self.create(client, run_id="run-2")

            self.assertEqual(second.status_code, 201)
            self.assertEqual(client.get(f"{RUNS_PATH}/run-1").status_code, 404)


class TestModelProbe(GatewayTestCase):
    def test_probe_reaches_the_driver_without_a_run(self):
        model = {
            "base_url": "http://llm:8000/v1",
            "model": "qwen",
            "api_key": "probe-secret",
        }
        runtime = {"temperature": 0.2, "max_tokens": 100}

        with self.client() as client:
            response = client.post(
                "/v1/model/probe",
                json={"model": model, "runtime": runtime},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["model"], "qwen")
        self.assertNotIn("probe-secret", response.text)
        self.assertEqual(len(self.driver.probed), 1)
        self.assertEqual(self.driver.probed[0][0].model, "qwen")
        self.assertEqual(self.driver.probed[0][1].max_tokens, 100)
        self.assertEqual(self.driver.started, [])

    def test_a_probe_error_does_not_echo_the_key(self):
        self.driver.probe_error = RunError(
            422, "model_invalid", "The run model could not be built."
        )

        with self.client() as client:
            response = client.post(
                "/v1/model/probe",
                json={
                    "model": {
                        "base_url": "http://llm:8000/v1",
                        "model": "qwen",
                        "api_key": "probe-secret",
                    }
                },
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "model_invalid")
        self.assertNotIn("probe-secret", response.text)

    def test_a_model_override_reaches_the_driver(self):
        model = {
            "base_url": "http://llm:8000/v1",
            "model": "qwen",
            "api_key": "run-secret",
        }

        with self.client() as client:
            created = self.create(client, model=model)
            self.events(client, "run-1")

        self.assertEqual(created.status_code, 201)
        self.assertNotIn("run-secret", created.text)
        self.assertEqual(self.driver.started[0].model.model, "qwen")
        self.assertIsNone(self.driver.started[0].runtime)


if __name__ == "__main__":
    unittest.main()
