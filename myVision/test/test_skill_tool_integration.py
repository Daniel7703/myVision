"""Integration tests for process skills exposed as ordinary chat tools.

The tests drive the MCP endpoint and the built-in chat loop with a stub process
skill in a temporary directory. The run token, the camera scope and the
approval gate are the ones a real run uses, so a process skill tool call is
held to the same contract as every other chat tool.
"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from joserfc.jwk import OctKey

from myVision.api.agent_permissions import gate_tool_call
from myVision.api.agent_tokens import FULL_MODE, READONLY_MODE, create_run_token
from myVision.api.chat import (
    _execute_pending_tools,
    _execute_tool_internal,
    _tool_calls_awaiting_approval,
)
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.mcp_server import INVALID_PARAMS, MCP_PATH, create_mcp_app
from myVision.chat.tooling import (
    tool_definitions_for_config,
    write_tool_names_for_config,
)
from myVision.config.chat import (
    ChatConfig,
    ChatSkillRuntimeConfig,
    ChatSkillsConfig,
)
from myVision.config.classification import SemanticSearchModelEnum
from myVision.genai.agent_skills import SkillRoot
from myVision.genai.skill_runtime import RuntimeLimits, SkillRuntime
from myVision.genai.skill_tools import ProcessSkillTools, process_skill_tool_specs
from myVision.genai.tool_registry import get_write_tool_names
from myVision.test.test_skill_tools import PARAMETERS, write_stub_skill

SECRET = OctKey.import_key(b"a" * 64)
INTERNAL_PORT = 5000


class ProcessSkillToolTestCase(unittest.IsolatedAsyncioTestCase):
    """A stub process skill, a real manager and an app around them."""

    async def asyncSetUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="frigate-skill-tools-")
        self.addCleanup(self._temporary.cleanup)
        base = Path(self._temporary.name)
        self.root = base / "chat_skills"
        self.root.mkdir()
        staging = base / "staging"
        staging.mkdir()
        self.roots = (SkillRoot(self.root, "user"),)
        patcher = patch(
            "myVision.genai.skill_tools.default_roots", return_value=self.roots
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        write_stub_skill(self.root, "clip-notes", parameters=PARAMETERS)
        write_stub_skill(self.root, "plain", capabilities=(), script="")

        self.config = SimpleNamespace(
            semantic_search=SimpleNamespace(
                enabled=False,
                model=SemanticSearchModelEnum.jinav2,
            ),
            classification=SimpleNamespace(custom={}),
            networking=SimpleNamespace(
                listen=SimpleNamespace(internal_port=INTERNAL_PORT)
            ),
            chat=ChatConfig(
                skills=ChatSkillsConfig(
                    runtime=ChatSkillRuntimeConfig(enabled=True),
                )
            ),
        )
        self.tools = ProcessSkillTools(
            runtime=SkillRuntime(
                denied_roots=(self.root,),
                staging_root=staging,
                limits=RuntimeLimits(
                    startup_timeout=5.0,
                    request_timeout=5.0,
                    shutdown_grace=1.0,
                    max_message_bytes=64 * 1024,
                ),
            )
        )
        self.addAsyncCleanup(self.tools.stop)
        self.frigate_app = SimpleNamespace(
            frigate_config=self.config,
            process_skill_tools=self.tools,
        )


class TestMcpProcessSkillTools(ProcessSkillToolTestCase):
    """Task 5.1: a run token, the camera scope and the approval gate still hold."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.app = create_mcp_app(self.frigate_app, SECRET)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver",
        )
        self.addAsyncCleanup(self.client.aclose)

    def token(self, *, mode: str = READONLY_MODE, run_id: str = "run-1") -> str:
        return create_run_token(
            SECRET,
            run_id=run_id,
            user="alice",
            role="admin",
            cameras=("front", "back"),
            mode=mode,
        )

    async def rpc(self, method: str, params: dict | None = None, *, token=None):
        body: dict = {"jsonrpc": "2.0", "id": 1, "method": method}

        if params is not None:
            body["params"] = params

        headers = {"Authorization": f"Bearer {token}"} if token else {}

        return await self.client.post(MCP_PATH, json=body, headers=headers)

    async def call_tool(self, name: str, arguments: dict | None = None, **kwargs):
        return await self.rpc(
            "tools/call", {"name": name, "arguments": arguments or {}}, **kwargs
        )

    def result_of(self, response) -> dict:
        payload = response.json()
        self.assertNotIn("error", payload, payload)
        return payload["result"]

    def error_of(self, response) -> dict:
        payload = response.json()
        self.assertIn("error", payload, payload)
        return payload["error"]

    async def test_the_skill_is_listed_in_both_permission_modes(self) -> None:
        for mode in (READONLY_MODE, FULL_MODE):
            with self.subTest(mode=mode):
                result = self.result_of(
                    await self.rpc("tools/list", token=self.token(mode=mode))
                )
                tools = {tool["name"]: tool for tool in result["tools"]}

                self.assertIn("skill_clip-notes", tools)
                self.assertEqual(
                    tools["skill_clip-notes"]["annotations"], {"readOnlyHint": True}
                )
                self.assertEqual(
                    set(tools["skill_clip-notes"]["inputSchema"]["properties"]),
                    {"input"},
                )
                # A prompt skill is not a tool, and the permission mode still
                # decides which write tools a run may see.
                self.assertNotIn("skill_plain", tools)
                self.assertNotIn("plain", tools)

                if mode == READONLY_MODE:
                    self.assertNotIn("set_camera_state", tools)
                else:
                    self.assertIn("set_camera_state", tools)

    async def test_a_call_without_a_run_token_is_rejected(self) -> None:
        response = await self.rpc("tools/list")

        self.assertEqual(response.status_code, 401)
        self.assertIn("run token", self.error_of(response)["message"])

    async def test_a_call_runs_the_skill_in_both_permission_modes(self) -> None:
        for mode in (READONLY_MODE, FULL_MODE):
            with self.subTest(mode=mode):
                result = self.result_of(
                    await self.call_tool(
                        "skill_clip-notes",
                        {"input": {"text": mode}},
                        token=self.token(mode=mode),
                    )
                )

                self.assertFalse(result["isError"])
                payload = json.loads(result["content"][0]["text"])
                self.assertEqual(payload["output"]["echo"], {"text": mode})
                # The skill received no file, no capability and no camera.
                self.assertEqual(payload["output"]["capabilities"], [])
                self.assertEqual(payload["output"]["inputs"], [])

    async def test_a_call_naming_a_camera_outside_the_scope_is_rejected(self) -> None:
        error = self.error_of(
            await self.call_tool(
                "skill_clip-notes",
                {"input": {}, "camera": "garage"},
                token=self.token(),
            )
        )

        self.assertEqual(error["code"], INVALID_PARAMS)
        self.assertIn("garage", error["message"])
        self.assertEqual(self.tools.states(), {})

    async def test_a_write_tool_still_pauses_for_approval_in_full_mode(self) -> None:
        result = self.result_of(
            await self.call_tool(
                "set_camera_state",
                {"camera": "front", "enabled": True},
                token=self.token(mode=FULL_MODE),
            )
        )

        self.assertTrue(result["isError"])
        self.assertIn("requires user approval", result["content"][0]["text"])

    async def test_a_write_tool_is_not_available_in_readonly_mode(self) -> None:
        error = self.error_of(
            await self.call_tool(
                "set_camera_state",
                {"camera": "front", "enabled": True},
                token=self.token(mode=READONLY_MODE),
            )
        )

        self.assertEqual(error["code"], INVALID_PARAMS)
        self.assertIn("permission mode", error["message"])

    async def test_the_skill_tool_is_approved_in_both_permission_modes(self) -> None:
        spec = next(
            spec
            for spec in process_skill_tool_specs(self.config)
            if spec.name == "skill_clip-notes"
        )

        for mode in (READONLY_MODE, FULL_MODE):
            with self.subTest(mode=mode):
                self.assertEqual(gate_tool_call(spec, mode), "approved")


class TestBuiltInLoopProcessSkillTools(ProcessSkillToolTestCase):
    """Task 5.1: the built-in chat loop treats a skill as a read tool."""

    def request(self) -> SimpleNamespace:
        return SimpleNamespace(app=self.frigate_app)

    async def test_the_loop_exposes_the_skill_next_to_the_chat_tools(self) -> None:
        tools = tool_definitions_for_config(self.config)
        names = [tool["function"]["name"] for tool in tools]

        self.assertIn("skill_clip-notes", names)
        self.assertNotIn("skill_plain", names)
        self.assertEqual(get_write_tool_names(tools) & {"skill_clip-notes"}, set())

    async def test_a_skill_call_runs_through_the_tool_executor(self) -> None:
        result = await _execute_tool_internal(
            "skill_clip-notes",
            {"input": {"text": "hi"}},
            self.request(),
            ["front"],
        )

        self.assertEqual(result["output"]["echo"], {"text": "hi"})

    async def test_a_skill_call_runs_as_a_pending_tool_call(self) -> None:
        pending = [
            {
                "id": "c1",
                "name": "skill_clip-notes",
                "arguments": {"input": {"text": "hi"}},
            }
        ]

        calls, results, _extra = await _execute_pending_tools(
            pending, self.request(), ["front"]
        )

        self.assertEqual(calls[0].name, "skill_clip-notes")
        self.assertEqual(
            json.loads(results[0]["content"])["output"]["echo"], {"text": "hi"}
        )

    async def test_a_skill_call_never_pauses_while_a_write_call_does(self) -> None:
        write_tools = write_tool_names_for_config(self.config)
        pending = [
            {"id": "c1", "name": "skill_clip-notes", "arguments": {"input": {}}},
            {"id": "c2", "name": "create_export", "arguments": {"camera": "front"}},
        ]

        awaiting = _tool_calls_awaiting_approval(
            pending, ChatCompletionRequest(), write_tools
        )

        self.assertNotIn("skill_clip-notes", write_tools)
        self.assertEqual([call["id"] for call in awaiting], ["c2"])

    async def test_a_registry_implementation_wins_over_the_reserved_prefix(
        self,
    ) -> None:
        handler = AsyncMock(return_value={"from": "registry"})

        with patch("myVision.api.chat.get_tool_implementation", return_value=handler):
            result = await _execute_tool_internal(
                "skill_clip-notes", {"input": {}}, self.request(), ["front"]
            )

        self.assertEqual(result, {"from": "registry"})
        handler.assert_awaited_once()
        self.assertEqual(self.tools.states(), {})

    async def test_an_unknown_tool_is_still_reported(self) -> None:
        result = await _execute_tool_internal("nope", {}, self.request(), [])

        self.assertEqual(result, {"error": "Unknown tool: nope"})

    async def test_a_skill_tool_of_a_disabled_runtime_is_unknown(self) -> None:
        self.config.chat.skills.runtime.enabled = False

        result = await _execute_tool_internal(
            "skill_clip-notes", {"input": {}}, self.request(), ["front"]
        )

        self.assertEqual(result, {"error": "Unknown tool: skill_clip-notes"})
        self.assertEqual(self.tools.states(), {})


if __name__ == "__main__":
    unittest.main()
