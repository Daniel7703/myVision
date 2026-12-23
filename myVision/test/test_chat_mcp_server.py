"""Tests for the MCP endpoint that exposes chat and memory tools to a harness."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from joserfc.jwk import OctKey

from myVision.api.agent_permissions import AlwaysAllowPolicy, exposed_tool_specs
from myVision.api.agent_tokens import FULL_MODE, READONLY_MODE, create_run_token
from myVision.api.mcp_server import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCP_DEFAULT_PORT,
    MCP_PATH,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    McpTool,
    build_mcp_settings,
    clear_artifacts,
    clear_extra_user_messages,
    create_mcp_app,
    create_mcp_server,
    enqueue_artifact,
    enqueue_extra_user_message,
    extra_mcp_tools,
    register_mcp_tool,
    take_artifacts,
    take_extra_user_messages,
    unregister_mcp_tool,
    validate_mcp_port,
)
from myVision.config.classification import SemanticSearchModelEnum
from myVision.genai.tool_registry import build_tool_specs

SECRET = OctKey.import_key(b"a" * 64)
OTHER_SECRET = OctKey.import_key(b"b" * 64)
INTERNAL_PORT = 5000

WRITE_TOOLS = {
    "set_camera_state",
    "start_camera_watch",
    "stop_camera_watch",
    "create_export",
    "create_report",
}


def _config(internal_port: int = INTERNAL_PORT) -> SimpleNamespace:
    return SimpleNamespace(
        semantic_search=SimpleNamespace(
            enabled=False,
            model=SemanticSearchModelEnum.jinav2,
        ),
        classification=SimpleNamespace(custom={}),
        networking=SimpleNamespace(listen=SimpleNamespace(internal_port=internal_port)),
    )


def _frigate_app(internal_port: int = INTERNAL_PORT) -> SimpleNamespace:
    return SimpleNamespace(frigate_config=_config(internal_port))


def _memory_tool(calls: list) -> McpTool:
    async def handler(claims, arguments):
        calls.append((claims, arguments))
        return {"memories": []}

    return McpTool(
        name="recall_memory",
        description="Recall saved memories.",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=handler,
    )


class McpServerTestCase(unittest.TestCase):
    """Shared client for the MCP endpoint, backed by a fake Frigate app."""

    def setUp(self) -> None:
        self.frigate_app = _frigate_app()
        self.app = create_mcp_app(self.frigate_app, SECRET)
        self.client = TestClient(self.app)

        for run_id in ("run-1", "run-2"):
            clear_extra_user_messages(run_id)
            clear_artifacts(run_id)
            self.addCleanup(clear_extra_user_messages, run_id)
            self.addCleanup(clear_artifacts, run_id)

    def token(
        self,
        *,
        mode: str = READONLY_MODE,
        cameras: tuple[str, ...] = ("front", "back"),
        run_id: str = "run-1",
        secret: OctKey = SECRET,
        **kwargs,
    ) -> str:
        return create_run_token(
            secret,
            run_id=run_id,
            user="alice",
            role="admin",
            cameras=cameras,
            mode=mode,
            **kwargs,
        )

    def rpc(
        self,
        method: str,
        params: dict | None = None,
        *,
        token: str | None = None,
        request_id: int | None = 1,
    ):
        body: dict = {"jsonrpc": "2.0", "method": method}

        if request_id is not None:
            body["id"] = request_id

        if params is not None:
            body["params"] = params

        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.post(MCP_PATH, json=body, headers=headers)

    def call_tool(self, name: str, arguments: dict | None = None, **kwargs):
        return self.rpc(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            **kwargs,
        )

    def result_of(self, response) -> dict:
        payload = response.json()
        self.assertNotIn("error", payload, payload)
        return payload["result"]

    def error_of(self, response) -> dict:
        payload = response.json()
        self.assertIn("error", payload, payload)
        return payload["error"]


class TestMcpAuthentication(McpServerTestCase):
    def test_missing_token_is_rejected(self):
        response = self.rpc("tools/list")

        self.assertEqual(response.status_code, 401)
        error = self.error_of(response)
        self.assertEqual(error["code"], INVALID_REQUEST)
        self.assertIn("run token", error["message"])

    def test_non_bearer_authorization_is_rejected(self):
        response = self.client.post(
            MCP_PATH,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": "Basic YWxpY2U6cHc="},
        )

        self.assertEqual(response.status_code, 401)

    def test_token_with_another_signature_is_rejected(self):
        response = self.rpc("tools/list", token=self.token(secret=OTHER_SECRET))

        self.assertEqual(response.status_code, 401)

    def test_expired_token_is_rejected(self):
        token = self.token(expires_at=int(time.time()) - 1)

        self.assertEqual(self.rpc("tools/list", token=token).status_code, 401)

    def test_token_of_a_finished_run_is_rejected(self):
        client = TestClient(
            create_mcp_app(self.frigate_app, SECRET, is_run_active=lambda run: False)
        )

        response = client.post(
            MCP_PATH,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {self.token()}"},
        )

        self.assertEqual(response.status_code, 401)

    def test_token_of_an_active_run_is_accepted(self):
        client = TestClient(
            create_mcp_app(
                self.frigate_app, SECRET, is_run_active=lambda run: run == "run-1"
            )
        )

        response = client.post(
            MCP_PATH,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {self.token()}"},
        )

        self.assertEqual(response.status_code, 200)


class TestMcpToolList(McpServerTestCase):
    def tool_names(self, mode: str) -> list[str]:
        result = self.result_of(self.rpc("tools/list", token=self.token(mode=mode)))
        return [tool["name"] for tool in result["tools"]]

    def test_readonly_mode_hides_write_tools(self):
        names = self.tool_names(READONLY_MODE)

        self.assertEqual(set(names) & WRITE_TOOLS, set())

    def test_full_mode_lists_write_tools(self):
        names = self.tool_names(FULL_MODE)

        self.assertTrue(WRITE_TOOLS.issubset(set(names)))

    def test_tool_list_matches_the_registry(self):
        for mode in (READONLY_MODE, FULL_MODE):
            with self.subTest(mode=mode):
                expected = [
                    spec.name for spec in exposed_tool_specs(build_tool_specs(), mode)
                ]
                self.assertEqual(self.tool_names(mode), expected)

    def test_only_chat_and_memory_tools_are_exposed(self):
        registry = {spec.name for spec in build_tool_specs()}
        calls: list = []
        register_mcp_tool(_memory_tool(calls))
        self.addCleanup(unregister_mcp_tool, "recall_memory")

        names = set(self.tool_names(FULL_MODE))

        self.assertEqual(names, registry | {"recall_memory"})
        self.assertEqual(len(extra_mcp_tools()), 1)

        unregister_mcp_tool("recall_memory")
        self.assertEqual(set(self.tool_names(FULL_MODE)), registry)

    def test_tool_definitions_use_the_mcp_shape(self):
        result = self.result_of(self.rpc("tools/list", token=self.token()))
        write_names = {spec.name for spec in build_tool_specs() if spec.is_write}

        for tool in result["tools"]:
            with self.subTest(tool=tool["name"]):
                self.assertEqual(
                    set(tool),
                    {"name", "description", "inputSchema", "annotations"},
                    tool,
                )
                self.assertIsInstance(tool["description"], str)
                self.assertEqual(tool["inputSchema"]["type"], "object")
                # The harness reads this hint to decide which calls pause for
                # an approval, so it must agree with the registry.
                self.assertEqual(
                    tool["annotations"],
                    {"readOnlyHint": tool["name"] not in write_names},
                )

    def test_unknown_method_is_rejected(self):
        error = self.error_of(
            self.rpc("admin/list", token=self.token()),
        )

        self.assertEqual(error["code"], METHOD_NOT_FOUND)


class TestMcpToolCalls(McpServerTestCase):
    def test_read_tool_runs_with_the_token_cameras(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value={"events": []}),
        ) as execute:
            response = self.call_tool(
                "search_objects",
                {"camera": "front"},
                token=self.token(),
            )

        result = self.result_of(response)
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), {"events": []})

        execute.assert_awaited_once()
        name, arguments, request, cameras = execute.await_args.args
        self.assertEqual(name, "search_objects")
        self.assertEqual(arguments, {"camera": "front"})
        self.assertEqual(cameras, ["front", "back"])
        self.assertEqual(request.headers.get("remote-user"), "alice")
        self.assertEqual(request.headers.get("remote-role"), "admin")
        self.assertEqual(getattr(request.state, "conversation_id", None), None)
        self.assertIs(request.app, self.frigate_app)

    def test_synthetic_request_carries_the_run_conversation(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value={}),
        ) as execute:
            self.call_tool(
                "search_objects",
                {"camera": "front"},
                token=self.token(conversation_id="conv-1"),
            )

        request = execute.await_args.args[2]
        self.assertEqual(request.state.conversation_id, "conv-1")

    def test_artifact_result_is_queued_for_the_run(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(
                return_value={
                    "artifact_id": "artifact1",
                    "name": "report.md",
                    "kind": "markdown",
                    "status": "ready",
                }
            ),
        ):
            response = self.call_tool(
                "search_objects",
                {"camera": "front"},
                token=self.token(),
            )

        self.assertFalse(self.result_of(response)["isError"])
        self.assertEqual(
            take_artifacts("run-1"),
            [
                {
                    "id": "artifact1",
                    "name": "report.md",
                    "kind": "markdown",
                    "status": "ready",
                }
            ],
        )
        self.assertEqual(take_artifacts("run-1"), [])

    def test_camera_outside_the_token_scope_is_rejected(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value={}),
        ) as execute:
            response = self.call_tool(
                "search_objects",
                {"camera": "garage"},
                token=self.token(),
            )

        error = self.error_of(response)
        self.assertEqual(error["code"], INVALID_PARAMS)
        self.assertIn("garage", error["message"])
        execute.assert_not_awaited()

    def test_camera_list_outside_the_token_scope_is_rejected(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value={}),
        ) as execute:
            response = self.call_tool(
                "get_recap",
                {"cameras": ["front", "garage"]},
                token=self.token(),
            )

        error = self.error_of(response)
        self.assertIn("garage", error["message"])
        execute.assert_not_awaited()

    def test_wildcard_camera_is_allowed(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value={"events": []}),
        ) as execute:
            response = self.call_tool(
                "search_objects",
                {"camera": "all"},
                token=self.token(),
            )

        self.assertNotIn("error", response.json())
        execute.assert_awaited_once()

    def test_write_tool_is_denied_in_readonly_mode(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value={}),
        ) as execute:
            response = self.call_tool(
                "set_camera_state",
                {"camera": "front", "state": "on"},
                token=self.token(mode=READONLY_MODE),
            )

        error = self.error_of(response)
        self.assertEqual(error["code"], INVALID_PARAMS)
        self.assertIn("permission mode", error["message"])
        execute.assert_not_awaited()

    def test_write_tool_needs_approval_in_full_mode(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value={}),
        ) as execute:
            response = self.call_tool(
                "create_export",
                {"camera": "front"},
                token=self.token(mode=FULL_MODE),
            )

        result = self.result_of(response)
        self.assertTrue(result["isError"])
        self.assertIn("approval", result["content"][0]["text"])
        execute.assert_not_awaited()

    def test_always_allowed_write_tool_runs(self):
        with tempfile.TemporaryDirectory() as tempdir:
            policy = AlwaysAllowPolicy(Path(tempdir) / "chat_always_allow.json")
            policy.allow("alice", "create_export")
            client = TestClient(
                create_mcp_app(self.frigate_app, SECRET, always_allow=policy)
            )

            with patch(
                "myVision.api.mcp_server._execute_tool_internal",
                new=AsyncMock(return_value={"export_id": "1"}),
            ) as execute:
                response = client.post(
                    MCP_PATH,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "create_export",
                            "arguments": {"camera": "front"},
                        },
                    },
                    headers={"Authorization": f"Bearer {self.token(mode=FULL_MODE)}"},
                )

        result = self.result_of(response)
        self.assertFalse(result["isError"])
        execute.assert_awaited_once()

    def test_tool_error_result_is_flagged(self):
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value={"error": "camera is offline"}),
        ):
            response = self.call_tool(
                "get_live_context",
                {"camera": "front"},
                token=self.token(),
            )

        result = self.result_of(response)
        self.assertTrue(result["isError"])
        self.assertIn("camera is offline", result["content"][0]["text"])

    def test_memory_tool_runs_for_the_token_user(self):
        calls: list = []
        register_mcp_tool(_memory_tool(calls))
        self.addCleanup(unregister_mcp_tool, "recall_memory")

        response = self.call_tool(
            "recall_memory",
            {"query": "dogs"},
            token=self.token(),
        )

        result = self.result_of(response)
        self.assertFalse(result["isError"])
        self.assertEqual(len(calls), 1)
        claims, arguments = calls[0]
        self.assertEqual(claims.user, "alice")
        self.assertEqual(claims.run_id, "run-1")
        self.assertEqual(arguments, {"query": "dogs"})

    def test_unknown_tool_is_rejected(self):
        error = self.error_of(
            self.call_tool("delete_everything", token=self.token()),
        )

        self.assertEqual(error["code"], INVALID_PARAMS)
        self.assertIn("delete_everything", error["message"])

    def test_missing_tool_name_is_rejected(self):
        error = self.error_of(
            self.rpc("tools/call", {"arguments": {}}, token=self.token()),
        )

        self.assertEqual(error["code"], INVALID_PARAMS)

    def test_arguments_must_be_an_object(self):
        error = self.error_of(
            self.rpc(
                "tools/call",
                {"name": "search_objects", "arguments": "front"},
                token=self.token(),
            ),
        )

        self.assertEqual(error["code"], INVALID_PARAMS)


class TestMcpImageResults(McpServerTestCase):
    IMAGE_PAYLOAD = {
        "id": "e1",
        "camera": "front",
        "label": "person",
        "_image_url": "data:image/jpeg;base64,AAAA",
        "_image_text": "Here is the thumbnail for event e1 (person on front).",
    }

    def call_image_tool(self, payload: dict, **kwargs) -> dict:
        with patch(
            "myVision.api.mcp_server._execute_tool_internal",
            new=AsyncMock(return_value=dict(payload)),
        ):
            response = self.call_tool(
                "get_event_image",
                {"event_id": "e1"},
                token=kwargs.pop("token", self.token()),
                **kwargs,
            )

        return self.result_of(response)

    def test_tool_result_drops_the_image_and_queues_a_user_message(self):
        result = self.call_image_tool(self.IMAGE_PAYLOAD)

        text = result["content"][0]["text"]
        self.assertNotIn("_image_url", text)
        self.assertNotIn("_image_text", text)
        self.assertNotIn("data:image", text)
        self.assertEqual(
            json.loads(text), {"id": "e1", "camera": "front", "label": "person"}
        )
        self.assertEqual({item["type"] for item in result["content"]}, {"text"})

        messages = take_extra_user_messages("run-1")
        self.assertEqual(len(messages), 1)
        message = messages[0]
        self.assertEqual(message["role"], "user")
        self.assertEqual(
            message["content"][0]["text"], self.IMAGE_PAYLOAD["_image_text"]
        )
        self.assertEqual(
            message["content"][1]["image_url"]["url"], self.IMAGE_PAYLOAD["_image_url"]
        )

    def test_live_frame_image_uses_the_default_text(self):
        self.call_image_tool(
            {"camera": "front", "_image_url": "data:image/jpeg;base64,BBBB"}
        )

        message = take_extra_user_messages("run-1")[0]

        self.assertEqual(
            message["content"][0]["text"],
            "Here is the current live image from camera 'front'.",
        )

    def test_result_without_an_image_queues_nothing(self):
        self.call_image_tool({"id": "e1", "camera": "front"})

        self.assertEqual(take_extra_user_messages("run-1"), [])

    def test_queued_messages_are_drained_once(self):
        self.call_image_tool(self.IMAGE_PAYLOAD)
        self.call_image_tool(self.IMAGE_PAYLOAD)

        self.assertEqual(len(take_extra_user_messages("run-1")), 2)
        self.assertEqual(take_extra_user_messages("run-1"), [])

    def test_queued_messages_are_scoped_to_their_run(self):
        self.call_image_tool(self.IMAGE_PAYLOAD)
        self.call_image_tool(self.IMAGE_PAYLOAD, token=self.token(run_id="run-2"))

        self.assertEqual(len(take_extra_user_messages("run-1")), 1)
        self.assertEqual(len(take_extra_user_messages("run-2")), 1)

    def test_clearing_drops_the_queued_messages(self):
        self.call_image_tool(self.IMAGE_PAYLOAD)
        clear_extra_user_messages("run-1")

        self.assertEqual(take_extra_user_messages("run-1"), [])

    def test_enqueue_keeps_the_order_of_the_calls(self):
        enqueue_extra_user_message("run-1", {"role": "user", "content": "first"})
        self.call_image_tool(self.IMAGE_PAYLOAD)

        messages = take_extra_user_messages("run-1")

        self.assertEqual(messages[0]["content"], "first")
        self.assertEqual(messages[1]["role"], "user")


class TestMcpArtifactQueue(McpServerTestCase):
    def test_enqueue_keeps_the_order_of_the_calls(self):
        enqueue_artifact("run-1", {"id": "first"})
        enqueue_artifact("run-1", {"id": "second"})

        self.assertEqual(take_artifacts("run-1"), [{"id": "first"}, {"id": "second"}])

    def test_queued_artifacts_are_drained_once(self):
        enqueue_artifact("run-1", {"id": "artifact1"})

        self.assertEqual(len(take_artifacts("run-1")), 1)
        self.assertEqual(take_artifacts("run-1"), [])

    def test_queued_artifacts_are_scoped_to_their_run(self):
        enqueue_artifact("run-1", {"id": "artifact1"})
        enqueue_artifact("run-2", {"id": "artifact2"})

        self.assertEqual(take_artifacts("run-1"), [{"id": "artifact1"}])
        self.assertEqual(take_artifacts("run-2"), [{"id": "artifact2"}])

    def test_clearing_drops_the_queued_artifacts(self):
        enqueue_artifact("run-1", {"id": "artifact1"})
        clear_artifacts("run-1")

        self.assertEqual(take_artifacts("run-1"), [])


class TestMcpProtocol(McpServerTestCase):
    def test_initialize_reports_the_protocol_version(self):
        result = self.result_of(self.rpc("initialize", token=self.token()))

        self.assertIn("protocolVersion", result)
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["serverInfo"]["name"], "frigate")

    def test_ping_answers_an_empty_result(self):
        self.assertEqual(self.result_of(self.rpc("ping", token=self.token())), {})

    def test_notification_returns_no_body(self):
        response = self.rpc(
            "notifications/initialized",
            token=self.token(),
            request_id=None,
        )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.content, b"")

    def test_invalid_json_returns_a_parse_error(self):
        response = self.client.post(
            MCP_PATH,
            content=b"{not json",
            headers={
                "Authorization": f"Bearer {self.token()}",
                "Content-Type": "application/json",
            },
        )

        error = self.error_of(response)
        self.assertEqual(error["code"], PARSE_ERROR)

    def test_malformed_request_is_rejected(self):
        response = self.client.post(
            MCP_PATH,
            json={"jsonrpc": "2.0", "id": 1, "method": 5},
            headers={"Authorization": f"Bearer {self.token()}"},
        )

        self.assertEqual(self.error_of(response)["code"], INVALID_REQUEST)

    def test_endpoint_serves_only_the_mcp_path(self):
        paths = {route.path for route in self.app.routes}

        self.assertEqual(paths, {MCP_PATH})


class TestMcpPortSafety(unittest.TestCase):
    def test_internal_port_is_refused(self):
        with self.assertRaises(ValueError):
            validate_mcp_port(INTERNAL_PORT, internal_port=INTERNAL_PORT)

    def test_default_port_is_not_the_internal_port(self):
        self.assertNotEqual(MCP_DEFAULT_PORT, INTERNAL_PORT)

    def test_out_of_range_ports_are_refused(self):
        for port in (0, -1, 70000, True, "5002"):
            with self.subTest(port=port):
                with self.assertRaises(ValueError):
                    validate_mcp_port(port, internal_port=INTERNAL_PORT)

    def test_settings_refuse_the_internal_port(self):
        with self.assertRaises(ValueError):
            build_mcp_settings(_config(), enabled=True, port=INTERNAL_PORT)

    def test_settings_accept_another_port(self):
        settings = build_mcp_settings(_config(), enabled=True, port=5002)

        self.assertEqual(settings.port, 5002)
        self.assertTrue(settings.enabled)

    def test_server_binds_the_configured_address(self):
        settings = build_mcp_settings(_config(), enabled=True, port=5002)
        server = create_mcp_server(create_mcp_app(_frigate_app(), SECRET), settings)

        self.assertEqual(server.config.port, 5002)
        self.assertNotEqual(server.config.port, INTERNAL_PORT)


if __name__ == "__main__":
    unittest.main()
