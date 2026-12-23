"""HTTP tests for the admin chat agent settings endpoints."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from myVision.api.chat_harness import HarnessRejected, HarnessUnavailable
from myVision.api.defs.tags import Tags
from myVision.genai.agent_skill_store import write_skill_registry
from myVision.genai.agent_skills import SKILL_FILENAME, SkillRoot
from myVision.genai.skill_deployment import _LATEST, DeploymentStatus
from myVision.genai.skill_runtime import SkillState
from myVision.models import Event, Recordings, ReviewSegment
from myVision.test.const import TEST_DB
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class _StubSkillTools:
    """Process skill tools that answer with one fixed runtime state."""

    def __init__(self, state: SkillState) -> None:
        self._state = state

    def state(self, name: str) -> SkillState:
        return self._state


def _state(*, available: bool, reason: str | None = None) -> SkillState:
    """Return the runtime state of one process skill."""
    return SkillState(
        name="clip-notes",
        available=available,
        reason=reason,
        protocol="1.0" if available else None,
        declared_capabilities=("file_inputs",),
        ready_capabilities=("file_inputs",) if available else (),
        capabilities=("file_inputs",) if available else (),
        busy=False,
    )


CHAT_CONFIG = {
    "harness": {
        "enabled": True,
        "url": "http://harness:8080",
        "mcp_url": "http://harness:8080/mcp",
        "model": {
            "base_url": "http://llm:8000/v1",
            "model": "qwen",
            "api_key": "saved-secret",
        },
        "runtime": {
            "temperature": 0.2,
            "max_tokens": 256,
            "timeout_seconds": 30,
            "max_retries": 1,
        },
    },
    "skills": {"enabled": ["camera-audit"]},
}

SKILL = """---
name: {name}
description: {description}
---

SECRET BODY
"""


def _write_skill(root: Path, name: str, description: str) -> None:
    directory = root / name
    directory.mkdir(parents=True)
    (directory / SKILL_FILENAME).write_text(
        SKILL.format(name=name, description=description),
        encoding="utf-8",
    )


def _write_manifest(root: Path, name: str, front_matter: str) -> None:
    directory = root / name
    directory.mkdir(parents=True)
    (directory / SKILL_FILENAME).write_text(
        f"---\n{front_matter}---\n\nSECRET BODY\n",
        encoding="utf-8",
    )
    (directory / "run").write_text("PRIVATE SCRIPT\n", encoding="utf-8")


CLIP_NOTES = """name: clip-notes
description: Write notes for a clip.
version: "1.2.0"
capabilities:
  - file_inputs
parameters:
  - name: threshold
    type: integer
    required: true
    description: How many frames to sample.
    default: 5
    minimum: 1
    maximum: 60
  - name: label
    type: string
    required: false
    choices:
      - front
      - back
    min_length: 1
    max_length: 20
"""

CLIP_NOTES_PARAMETERS = [
    {
        "name": "threshold",
        "type": "integer",
        "required": True,
        "description": "How many frames to sample.",
        "default": 5,
        "choices": None,
        "minimum": 1.0,
        "maximum": 60.0,
        "min_length": None,
        "max_length": None,
        "items": None,
    },
    {
        "name": "label",
        "type": "string",
        "required": False,
        "description": "",
        "default": None,
        "choices": ["front", "back"],
        "minimum": None,
        "maximum": None,
        "min_length": 1,
        "max_length": 20,
        "items": None,
    },
]


class TestChatSettingsHttp(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
            "chat": CHAT_CONFIG,
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }
        self.app = super().create_app()
        self.client = AuthTestClient(self.app)

    def test_routes_are_registered(self):
        paths = self.app.openapi()["paths"]

        self.assertIn("/chat/skills", paths)
        self.assertIn("/chat/skills/{name}/parameters", paths)
        self.assertIn("/chat/harness/status", paths)
        self.assertIn("/chat/harness/probe", paths)
        self.assertEqual(Tags.chat.value, "Chat")

    def test_skills_are_listed_without_bodies_or_roots(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        user = base / "user"
        builtin = base / "builtin"
        _write_skill(user, "shared", "user description")
        _write_skill(user, "user-only", "A user skill.")
        _write_skill(builtin, "shared", "builtin description")
        broken = user / "broken"
        broken.mkdir()
        (broken / SKILL_FILENAME).write_text("---\nname: broken\n---\n")

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(
                SkillRoot(user, "user"),
                SkillRoot(builtin, "builtin"),
            ),
        ):
            response = self.client.get("/chat/skills")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        names = [skill["name"] for skill in payload["skills"]]
        self.assertIn("shared", names)
        self.assertIn("user-only", names)
        shared = next(skill for skill in payload["skills"] if skill["name"] == "shared")
        self.assertEqual(shared["source"], "user")
        self.assertEqual(shared["description"], "user description")
        self.assertNotIn("shared", [item["name"] for item in payload["problems"]])
        self.assertIn("broken", [item["name"] for item in payload["problems"]])
        self.assertIn("description", payload["problems"][0]["reason"])
        self.assertNotIn("SECRET BODY", response.text)
        self.assertNotIn(str(user), response.text)
        self.assertNotIn(str(builtin), response.text)

    def test_skills_require_admin(self):
        response = self.client.get(
            "/chat/skills",
            headers={"remote-user": "viewer", "remote-role": "viewer"},
        )

        self.assertEqual(response.status_code, 403)

    def test_skills_return_declared_parameters_and_registry_information(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        user = Path(temp.name) / "user"
        _write_manifest(user, "clip-notes", CLIP_NOTES)
        _write_skill(user, "plain", "A prompt skill.")

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(SkillRoot(user, "user"),),
        ):
            response = self.client.get("/chat/skills")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        skills = {skill["name"]: skill for skill in payload["skills"]}
        self.assertEqual(sorted(skills), ["clip-notes", "plain"])

        clip_notes = skills["clip-notes"]
        self.assertEqual(clip_notes["source"], "user")
        self.assertEqual(clip_notes["kind"], "process")
        self.assertEqual(clip_notes["parameters"], CLIP_NOTES_PARAMETERS)
        self.assertEqual(
            clip_notes["registry"],
            {
                "source": "user",
                "status": "unavailable",
                "status_reason": "The executable skill runtime is not enabled.",
                "version": "1.2.0",
                "capabilities": ["file_inputs"],
                "platform_hints": [],
                "dependency_hints": [],
                "unlockable_ui_items": [],
            },
        )

        plain = skills["plain"]
        self.assertEqual(plain["kind"], "prompt")
        self.assertNotIn("parameters", plain)
        self.assertEqual(
            plain["registry"],
            {
                "source": "user",
                "status": "valid",
                "status_reason": None,
                "version": None,
                "capabilities": [],
                "platform_hints": [],
                "dependency_hints": [],
                "unlockable_ui_items": [],
            },
        )

        # No body, script, secret, path or database information is returned.
        self.assertNotIn("SECRET BODY", response.text)
        self.assertNotIn("PRIVATE SCRIPT", response.text)
        self.assertNotIn("saved-secret", response.text)
        self.assertNotIn(SKILL_FILENAME, response.text)
        self.assertNotIn(str(user), response.text)
        self.assertNotIn(os.path.basename(TEST_DB), response.text)

    def test_a_failed_skill_shows_only_its_name_and_reason(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        user = Path(temp.name) / "user"
        _write_manifest(
            user,
            "broken",
            "name: broken\ndescription: A broken skill.\ncapabilities: file_inputs\n",
        )
        _write_manifest(user, "clip-notes", CLIP_NOTES)

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(SkillRoot(user, "user"),),
        ):
            response = self.client.get("/chat/skills")

        self.assertEqual(response.status_code, 200)
        payload = response.json()

        # The failed skill is not an item that can be enabled, and the valid
        # skill next to it is still managed with everything it declares.
        self.assertEqual([skill["name"] for skill in payload["skills"]], ["clip-notes"])
        self.assertEqual(payload["skills"][0]["parameters"], CLIP_NOTES_PARAMETERS)
        self.assertEqual(
            payload["problems"],
            [
                {
                    "name": "broken",
                    "reason": (
                        "the capabilities field must be a list of capability names"
                    ),
                }
            ],
        )
        self.assertNotIn("SECRET BODY", response.text)
        self.assertNotIn("PRIVATE SCRIPT", response.text)

    def test_an_enabled_runtime_exposes_a_process_skill_as_a_read_tool(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        user = Path(temp.name) / "user"
        _write_manifest(user, "clip-notes", CLIP_NOTES)
        roots = (SkillRoot(user, "user"),)

        with patch("myVision.genai.skill_tools.default_roots", return_value=roots):
            # The runtime is off by default, so no process skill is a tool.
            response = self.client.get("/chat/tools")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(
                "skill_clip-notes",
                [tool["function"]["name"] for tool in response.json()["tools"]],
            )

            self.minimal_config["chat"] = {
                **CHAT_CONFIG,
                "skills": {
                    "enabled": ["clip-notes"],
                    "runtime": {"enabled": True},
                },
            }
            self.app = super().create_app()
            self.client = AuthTestClient(self.app)
            response = self.client.get("/chat/tools")

        self.assertEqual(response.status_code, 200)
        tools = {tool["function"]["name"]: tool for tool in response.json()["tools"]}
        self.assertIn("skill_clip-notes", tools)
        self.assertEqual(tools["skill_clip-notes"]["access"], "read")
        self.assertEqual(
            set(tools["skill_clip-notes"]["function"]["parameters"]["properties"]),
            {"input"},
        )

    def test_the_registry_status_overlays_what_the_runtime_knows(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        user = Path(temp.name) / "user"
        _write_manifest(user, "clip-notes", CLIP_NOTES)
        roots = (SkillRoot(user, "user"),)
        self.minimal_config["chat"] = {
            **CHAT_CONFIG,
            "skills": {
                "enabled": ["clip-notes"],
                "runtime": {"enabled": True},
            },
        }
        self.app = super().create_app()
        self.client = AuthTestClient(self.app)

        with (
            patch("myVision.api.chat_settings.default_roots", return_value=roots),
            patch("myVision.genai.skill_tools.default_roots", return_value=roots),
        ):
            # A skill the runtime can serve is valid.
            self.app.process_skill_tools = _StubSkillTools(_state(available=True))
            response = self.client.get("/chat/skills")
            registry = response.json()["skills"][0]["registry"]
            self.assertEqual(registry["status"], "valid")
            self.assertIsNone(registry["status_reason"])

            # A skill that stopped serving carries the readable reason.
            self.app.process_skill_tools = _StubSkillTools(
                _state(available=False, reason="the skill process was killed")
            )
            response = self.client.get("/chat/skills")
            registry = response.json()["skills"][0]["registry"]
            self.assertEqual(registry["status"], "unavailable")
            self.assertEqual(registry["status_reason"], "the skill process was killed")

            # A skill the runtime never started says so.
            self.app.process_skill_tools = None
            response = self.client.get("/chat/skills")
            registry = response.json()["skills"][0]["registry"]
            self.assertEqual(registry["status"], "unavailable")
            self.assertEqual(
                registry["status_reason"], "The skill has not been started."
            )

        self.assertNotIn("SECRET BODY", response.text)
        self.assertNotIn("PRIVATE SCRIPT", response.text)
        self.assertNotIn(str(user), response.text)

    def test_skills_return_the_latest_deployment_status(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        user = Path(temp.name) / "user"
        _write_manifest(
            user,
            "deployed",
            CLIP_NOTES.replace("name: clip-notes", "name: deployed"),
        )
        _write_manifest(
            user,
            "failed",
            CLIP_NOTES.replace("name: clip-notes", "name: failed"),
        )
        _write_skill(user, "plain", "A prompt skill.")
        _write_manifest(
            user,
            "redacted",
            CLIP_NOTES.replace("name: clip-notes", "name: redacted"),
        )
        write_skill_registry(
            "redacted",
            json.dumps(
                {
                    "version": 1,
                    "name": "redacted",
                    "start_command": None,
                    "phase": "install",
                    "result": "failure",
                    "reason": (
                        "The dependency installation failed at "
                        "https://user:super-secret@example.invalid/simple"
                    ),
                    "updated_at": time.time(),
                }
            ),
            user_root=user,
        )

        reason = (
            "The skill deployed passed its smoke test and its start command is "
            "registered."
        )
        write_skill_registry(
            "deployed",
            json.dumps(
                {
                    "version": 1,
                    "name": "deployed",
                    "start_command": "./run",
                    "phase": "register",
                    "result": "success",
                    "reason": reason,
                    "updated_at": time.time(),
                }
            ),
            user_root=user,
        )
        # A deployment that failed leaves nothing on disk, so its status only
        # lives in the process that ran it.
        _LATEST["failed"] = DeploymentStatus(
            name="failed",
            phase="smoke",
            result="failure",
            reason="The smoke test failed: the skill process ended unexpectedly",
            start_command=None,
            updated_at=time.time(),
        )
        self.addCleanup(_LATEST.pop, "failed", None)

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(SkillRoot(user, "user"),),
        ):
            response = self.client.get("/chat/skills")
            denied = self.client.get(
                "/chat/skills",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(denied.status_code, 403)
        self.assertNotIn("deployment", denied.text)

        skills = {skill["name"]: skill for skill in response.json()["skills"]}
        self.assertEqual(
            skills["deployed"]["deployment"],
            {
                "phase": "register",
                "result": "success",
                "reason": reason,
                "start_command": "./run",
                "deployed_files": True,
            },
        )
        self.assertEqual(
            skills["failed"]["deployment"],
            {
                "phase": "smoke",
                "result": "failure",
                "reason": (
                    "The smoke test failed: the skill process ended unexpectedly"
                ),
                "start_command": None,
                "deployed_files": False,
            },
        )
        self.assertEqual(
            skills["plain"]["deployment"],
            {
                "phase": None,
                "result": "not_deployed",
                "reason": "This skill has not been deployed.",
                "start_command": None,
                "deployed_files": False,
            },
        )

        # The status is read-only: the endpoint offers no way to change it.
        paths = self.app.openapi()["paths"]
        self.assertEqual(sorted(paths["/chat/skills"]), ["get"])
        self.assertEqual(
            [path for path in paths if "deploy" in path.lower()],
            [],
        )

        # No body, script, secret, path or database information is returned.
        self.assertNotIn("SECRET BODY", response.text)
        self.assertNotIn("PRIVATE SCRIPT", response.text)
        self.assertNotIn("saved-secret", response.text)
        self.assertNotIn(SKILL_FILENAME, response.text)
        self.assertNotIn(str(user), response.text)
        self.assertNotIn(os.path.basename(TEST_DB), response.text)

        # A credentialed dependency address is redacted, not returned.
        self.assertEqual(
            skills["redacted"]["deployment"]["reason"],
            "The dependency installation failed at https://***@example.invalid/simple",
        )
        self.assertNotIn("super-secret", response.text)
        self.assertNotIn("super-secret", denied.text)

    def test_status_reports_the_genai_chat_model(self):
        self.app.genai_manager = SimpleNamespace(
            role_info=lambda: {
                "chat": {"name": "local", "model": "qwen", "context_size": 8192}
            }
        )
        with patch(
            "myVision.api.chat_settings.HarnessClient.health",
            new=AsyncMock(return_value={"status": "ready", "model": "env-model"}),
        ):
            response = self.client.get("/chat/harness/status")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["enabled"])
        self.assertTrue(payload["reachable"])
        self.assertEqual(payload["model_provider"], "local")
        self.assertEqual(payload["model_name"], "qwen")
        self.assertNotIn("model_source", payload)
        self.assertEqual(payload["mcp_url"], "http://harness:8080/mcp")
        self.assertIsInstance(payload["skill_count"], int)
        self.assertIsNone(payload["last_error"])
        self.assertNotIn("saved-secret", response.text)

    def test_status_without_a_chat_role_reports_no_model(self):
        self.app.genai_manager = SimpleNamespace(role_info=lambda: {})
        with patch(
            "myVision.api.chat_settings.HarnessClient.health",
            new=AsyncMock(return_value={"status": "ready", "model": "env-model"}),
        ):
            response = self.client.get("/chat/harness/status")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIsNone(payload["model_provider"])
        self.assertIsNone(payload["model_name"])
        self.assertNotIn("model_source", payload)

    def test_status_does_not_report_a_connection_error_when_disabled(self):
        self.app.frigate_config.chat.harness.enabled = False

        with patch(
            "myVision.api.chat_settings.HarnessClient.health",
            new=AsyncMock(side_effect=AssertionError("must not connect")),
        ):
            response = self.client.get("/chat/harness/status")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["enabled"])
        self.assertIsNone(payload["reachable"])
        self.assertIsNone(payload["last_error"])

    def test_status_reports_a_sanitized_error(self):
        with patch(
            "myVision.api.chat_settings.HarnessClient.health",
            new=AsyncMock(
                side_effect=HarnessUnavailable(
                    "connection refused api_key=sk-secret Authorization: Bearer abc"
                )
            ),
        ):
            response = self.client.get("/chat/harness/status")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["reachable"])
        self.assertIsNotNone(payload["last_error"])
        self.assertNotIn("sk-secret", response.text)
        self.assertNotIn("Bearer abc", response.text)
        self.assertNotIn("saved-secret", response.text)

    def test_status_requires_admin(self):
        response = self.client.get(
            "/chat/harness/status",
            headers={"remote-user": "viewer", "remote-role": "viewer"},
        )

        self.assertEqual(response.status_code, 403)

    def test_probe_tests_connection_and_model(self):
        health = AsyncMock(return_value={"status": "ready", "model": "env-model"})
        probe = AsyncMock(
            return_value={"success": True, "model": "probe-model", "latency_ms": 12.0}
        )

        with (
            patch("myVision.api.chat_settings.HarnessClient.health", new=health),
            patch("myVision.api.chat_settings.HarnessClient.probe_model", new=probe),
        ):
            response = self.client.post(
                "/chat/harness/probe",
                json={
                    "url": "http://harness:8080/",
                    "model": {
                        "base_url": "http://llm:8000/v1",
                        "model": "qwen",
                        "api_key": "temporary-secret",
                    },
                    "runtime": {"temperature": 0.5, "max_tokens": 128},
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])
        self.assertTrue(payload["reachable"])
        self.assertEqual(payload["model"], "probe-model")
        self.assertIsInstance(payload["latency_ms"], float)
        self.assertIsNone(payload["error"])
        self.assertNotIn("temporary-secret", response.text)
        health.assert_awaited_once()
        probe.assert_awaited_once()
        self.assertEqual(probe.await_args.args[0]["api_key"], "temporary-secret")

    def test_probe_restores_a_saved_key_placeholder(self):
        probe = AsyncMock(
            return_value={"success": True, "model": "qwen", "latency_ms": 1.0}
        )

        with (
            patch(
                "myVision.api.chat_settings.HarnessClient.health",
                new=AsyncMock(return_value={"status": "ready"}),
            ),
            patch("myVision.api.chat_settings.HarnessClient.probe_model", new=probe),
        ):
            response = self.client.post(
                "/chat/harness/probe",
                json={
                    "url": "http://harness:8080",
                    "model": {
                        "base_url": "http://llm:8000/v1",
                        "model": "qwen",
                        "api_key": "__FRIGATE_SAVED_CREDENTIAL__",
                    },
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertEqual(probe.await_args.args[0]["api_key"], "saved-secret")
        self.assertNotIn("saved-secret", response.text)

    def test_probe_reports_a_connection_failure(self):
        with patch(
            "myVision.api.chat_settings.HarnessClient.health",
            new=AsyncMock(side_effect=HarnessUnavailable("connection refused")),
        ):
            response = self.client.post(
                "/chat/harness/probe",
                json={"url": "http://harness:8080"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["success"])
        self.assertFalse(payload["reachable"])
        self.assertIn("connection refused", payload["error"])

    def test_probe_reports_a_model_failure_without_the_key(self):
        with (
            patch(
                "myVision.api.chat_settings.HarnessClient.health",
                new=AsyncMock(return_value={"status": "ready", "model": "env-model"}),
            ),
            patch(
                "myVision.api.chat_settings.HarnessClient.probe_model",
                new=AsyncMock(
                    side_effect=HarnessRejected(
                        400, "invalid_model", "bad key sk-secret"
                    )
                ),
            ),
        ):
            response = self.client.post(
                "/chat/harness/probe",
                json={
                    "url": "http://harness:8080",
                    "model": {
                        "base_url": "http://llm:8000/v1",
                        "model": "nope",
                        "api_key": "sk-secret",
                    },
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["success"])
        self.assertTrue(payload["reachable"])
        self.assertNotIn("sk-secret", response.text)

    def test_probe_rejects_an_invalid_url(self):
        for url in ("", "harness:8080", "ftp://harness", "http://user:pass@harness"):
            with self.subTest(url=url):
                response = self.client.post(
                    "/chat/harness/probe",
                    json={"url": url},
                )

                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json()["success"])

    def test_probe_requires_admin(self):
        response = self.client.post(
            "/chat/harness/probe",
            json={"url": "http://harness:8080"},
            headers={"remote-user": "viewer", "remote-role": "viewer"},
        )

        self.assertEqual(response.status_code, 403)

    def test_settings_are_not_written_by_probe(self):
        before = self.app.frigate_config.chat.harness.model_dump(
            mode="json", exclude_none=True
        )

        with (
            patch(
                "myVision.api.chat_settings.HarnessClient.health",
                new=AsyncMock(return_value={"status": "ready"}),
            ),
            patch(
                "myVision.api.chat_settings.HarnessClient.probe_model",
                new=AsyncMock(return_value={"success": True, "model": "qwen"}),
            ),
        ):
            self.client.post(
                "/chat/harness/probe",
                json={
                    "url": "http://harness:8080",
                    "model": {
                        "base_url": "http://other:8000/v1",
                        "model": "other",
                        "api_key": "other-secret",
                    },
                },
            )

        after = self.app.frigate_config.chat.harness.model_dump(
            mode="json", exclude_none=True
        )
        self.assertEqual(before, after)

    def _user_root(self) -> Path:
        """Return a temporary user skills root with the clip-notes manifest."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        user = Path(temp.name) / "user"
        _write_manifest(user, "clip-notes", CLIP_NOTES)
        _write_skill(user, "plain", "A prompt skill.")
        return user

    def test_parameters_are_saved_without_returning_a_value(self):
        user = self._user_root()

        with (
            patch(
                "myVision.api.chat_settings.default_roots",
                return_value=(SkillRoot(user, "user"),),
            ),
            self.assertLogs("myVision.genai.agent_skill_store", level="INFO") as logs,
        ):
            response = self.client.patch(
                "/chat/skills/clip-notes/parameters",
                json={"values": {"threshold": 12, "label": "back"}},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(set(payload), {"success", "name", "saved"})
        self.assertTrue(payload["success"])
        self.assertEqual(payload["name"], "clip-notes")
        self.assertEqual(payload["saved"], ["label", "threshold"])

        # The response and the audit record carry no value, no body and no path.
        self.assertNotIn("back", response.text)
        self.assertNotIn("SECRET BODY", response.text)
        self.assertNotIn("PRIVATE SCRIPT", response.text)
        self.assertNotIn(str(user), response.text)
        audit = "\n".join(logs.output)
        self.assertIn("set_parameters", audit)
        self.assertIn("operator=admin", audit)
        self.assertNotIn("back", audit)

        stored = json.loads(
            (user / ".params" / "clip-notes.json").read_text(encoding="utf-8")
        )
        self.assertEqual(stored["values"], {"threshold": 12, "label": "back"})

    def test_a_saved_value_is_merged_and_a_null_removes_it(self):
        user = self._user_root()

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(SkillRoot(user, "user"),),
        ):
            self.client.patch(
                "/chat/skills/clip-notes/parameters",
                json={"values": {"threshold": 12, "label": "back"}},
            )
            response = self.client.patch(
                "/chat/skills/clip-notes/parameters",
                json={"values": {"label": None}},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["saved"], ["threshold"])
        stored = json.loads(
            (user / ".params" / "clip-notes.json").read_text(encoding="utf-8")
        )
        self.assertEqual(stored["values"], {"threshold": 12})

    def test_an_illegal_parameter_value_is_refused_and_nothing_is_written(self):
        user = self._user_root()

        with (
            patch(
                "myVision.api.chat_settings.default_roots",
                return_value=(SkillRoot(user, "user"),),
            ),
            self.assertLogs("myVision.genai.agent_skill_store", level="INFO") as logs,
        ):
            response = self.client.patch(
                "/chat/skills/clip-notes/parameters",
                json={"values": {"threshold": 500, "label": "sideways"}},
            )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload["success"])
        self.assertIn("threshold", payload["message"])
        self.assertNotIn("500", payload["message"])
        self.assertNotIn("sideways", response.text)
        self.assertNotIn("sideways", "\n".join(logs.output))

        # A refused write leaves the store exactly as it was.
        self.assertFalse((user / ".params").exists())

    def test_a_skill_without_parameters_is_refused(self):
        user = self._user_root()

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(SkillRoot(user, "user"),),
        ):
            response = self.client.patch(
                "/chat/skills/plain/parameters",
                json={"values": {"threshold": 5}},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("does not declare any parameters", response.json()["message"])
        self.assertFalse((user / ".params").exists())

    def test_an_unknown_skill_is_refused(self):
        user = self._user_root()

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(SkillRoot(user, "user"),),
        ):
            response = self.client.patch(
                "/chat/skills/missing/parameters",
                json={"values": {}},
            )

        self.assertEqual(response.status_code, 404)
        self.assertIn("missing", response.json()["message"])

    def test_a_name_that_is_not_a_plain_name_is_refused(self):
        user = self._user_root()

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(SkillRoot(user, "user"),),
        ):
            # A name that reaches the endpoint is refused by the store, and a
            # name that carries a separator never reaches it at all.
            for name, status_code in (
                (".hidden", 400),
                ("bad%20name", 400),
                ("..%2Fevil", 404),
            ):
                with self.subTest(name=name):
                    response = self.client.patch(
                        f"/chat/skills/{name}/parameters",
                        json={"values": {}},
                    )

                    self.assertEqual(response.status_code, status_code)
                    self.assertFalse(response.json().get("success", False))

        self.assertFalse((user / ".params").exists())

    def test_parameters_require_admin(self):
        response = self.client.patch(
            "/chat/skills/clip-notes/parameters",
            json={"values": {"threshold": 5}},
            headers={"remote-user": "viewer", "remote-role": "viewer"},
        )

        self.assertEqual(response.status_code, 403)

    def test_saving_parameters_does_not_enable_the_runtime(self):
        user = self._user_root()
        before = self.app.frigate_config.chat.skills.model_dump(
            mode="json", exclude_none=True
        )

        with patch(
            "myVision.api.chat_settings.default_roots",
            return_value=(SkillRoot(user, "user"),),
        ):
            response = self.client.patch(
                "/chat/skills/clip-notes/parameters",
                json={"values": {"threshold": 12}},
            )

        self.assertEqual(response.status_code, 200)
        after = self.app.frigate_config.chat.skills.model_dump(
            mode="json", exclude_none=True
        )
        self.assertEqual(before, after)
        self.assertFalse(self.app.frigate_config.chat.skills.runtime.enabled)


if __name__ == "__main__":
    unittest.main()
