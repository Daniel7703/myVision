"""Tests for the skill deployment agent.

Every test drives a deployment against a temporary pair of skill roots. A
dependency installer is always a stub, so no test installs a package, opens a
network connection or leaves a process behind.
"""

import asyncio
import contextlib
import io
import json
import os
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from joserfc.jwk import OctKey

from myVision.api.agent_permissions import (
    AlwaysAllowPolicy,
    exposed_tool_specs,
    gate_tool_call,
)
from myVision.api.agent_tokens import FULL_MODE, READONLY_MODE, create_run_token
from myVision.api.chat import (
    TOOL_REJECTED_RESULT,
    _execute_create_skill,
    _execute_delete_skill,
    _execute_pending_tools,
    _execute_tool_internal,
    _tool_calls_awaiting_approval,
)
from myVision.api.chat_settings import get_chat_skills
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.mcp_server import MCP_PATH, create_mcp_app
from myVision.chat.tooling import (
    tool_definitions_for_config,
    write_tool_names_for_config,
)
from myVision.config.chat import ChatSkillDeploymentConfig, ChatSkillsConfig
from myVision.genai.agent_skill_store import (
    DEPLOYMENT_DIRNAME,
    REGISTRY_FILENAME,
    SKILL_BODY_MAX_BYTES,
    SkillStoreError,
    read_skill_registry,
    registry_path,
    write_skill_registry,
)
from myVision.genai.agent_skills import (
    SKILL_FILENAME,
    SkillRoot,
    discover_skills,
)
from myVision.genai.skill_deployment import (
    _ACTIVE,
    _LATEST,
    DECLARATION_FILENAME,
    DEPLOYMENT_DISABLED_REASON,
    DEPLOYMENT_TOOL_NAME,
    ENV_ALLOWLIST,
    InstallOutcome,
    InstallRequest,
    _child_environment,
    cancel_deployment,
    deploy_skill,
    deployment_settings,
    deployment_status,
    probe_environment,
    read_requirements,
)
from myVision.genai.tool_registry import build_tool_specs

SOURCE = "https://example.invalid/simple"

# A stub entry point that speaks the protocol of the executable skill runtime.
RUN_SCRIPT = """#!/usr/bin/env python3
import json
import sys
import time

DELAY = __DELAY__

if DELAY:
    time.sleep(DELAY)

sys.stdout.write(
    json.dumps(
        {"protocol": "1.0", "type": "ready", "capabilities": ["file_inputs"]}
    )
    + "\\n"
)
sys.stdout.flush()

while True:
    line = sys.stdin.readline()

    if not line:
        break

    if json.loads(line)["type"] == "shutdown":
        break
"""

# A stub entry point that answers nothing and exits at once.
BROKEN_SCRIPT = """#!/usr/bin/env python3
import sys

sys.exit(1)
"""


def _tree(directory: Path) -> list[str]:
    """Return every path below a directory, relative to it and sorted."""
    if not directory.exists():
        return []

    return sorted(str(path.relative_to(directory)) for path in directory.rglob("*"))


class DeploymentTestCase(unittest.IsolatedAsyncioTestCase):
    """A temporary pair of skill roots with a configuration stub."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.user_root = base / "chat_skills"
        self.builtin_root = base / "skills"
        self.user_root.mkdir()
        self.builtin_root.mkdir()
        self.roots = (
            SkillRoot(self.user_root, "user"),
            SkillRoot(self.builtin_root, "builtin"),
        )
        # The latest status of a failed deployment lives in the process, so
        # every test starts without one.
        _ACTIVE.clear()
        _LATEST.clear()
        self.addCleanup(_ACTIVE.clear)
        self.addCleanup(_LATEST.clear)

    def config(
        self,
        *,
        enabled: bool = True,
        sources: tuple[str, ...] = (),
        runtime: bool = True,
        retries: int = 1,
        install: float = 10.0,
        smoke: float = 5.0,
        events: int = 64,
        enabled_skills: tuple[str, ...] = (),
    ) -> SimpleNamespace:
        """Return a Frigate config stub with the deployment limits."""
        return SimpleNamespace(
            proxy=SimpleNamespace(separator=","),
            semantic_search=SimpleNamespace(enabled=False, model="other"),
            classification=SimpleNamespace(custom={}),
            chat=SimpleNamespace(
                skills=SimpleNamespace(
                    enabled=list(enabled_skills),
                    runtime=SimpleNamespace(enabled=runtime),
                    deployment=SimpleNamespace(
                        enabled=enabled,
                        allowed_sources=list(sources),
                        install_timeout_seconds=install,
                        smoke_timeout_seconds=smoke,
                        retries=retries,
                        max_phase_events=events,
                    ),
                )
            ),
        )

    def request(
        self,
        *,
        role: str = "admin",
        user: str = "alice",
        config: SimpleNamespace | None = None,
    ) -> SimpleNamespace:
        """Return a request stub for the chat tool executor."""
        return SimpleNamespace(
            app=SimpleNamespace(frigate_config=config or self.config()),
            headers={"remote-role": role, "remote-user": user},
        )

    @contextlib.contextmanager
    def temporary_roots(self):
        """Point every module that scans skill roots at the temporary roots."""
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                patch(
                    "myVision.genai.skill_deployment.default_roots",
                    return_value=self.roots,
                )
            )
            stack.enter_context(
                patch(
                    "myVision.genai.skill_tools.default_roots", return_value=self.roots
                )
            )
            stack.enter_context(
                patch(
                    "myVision.genai.agent_skill_store.user_skills_dir",
                    return_value=self.user_root,
                )
            )
            stack.enter_context(
                patch(
                    "myVision.genai.agent_skill_store.builtin_skills_dir",
                    return_value=self.builtin_root,
                )
            )
            yield

    def write_skill(
        self,
        name: str,
        *,
        root: Path | None = None,
        capabilities: tuple[str, ...] = ("file_inputs",),
        entry: str | None = RUN_SCRIPT,
        delay: float = 0.0,
        declaration: dict | None = None,
    ) -> Path:
        """Write a skill directory and return it."""
        directory = (root or self.user_root) / name
        directory.mkdir(parents=True, exist_ok=True)
        lines = [
            "---",
            f"name: {name}",
            f"description: A stub skill named {name}.",
        ]

        if capabilities:
            lines.append("capabilities:")
            lines.extend(f"  - {capability}" for capability in capabilities)

        lines.append("---")
        (directory / SKILL_FILENAME).write_text(
            "\n".join(lines) + "\n\nThe body of the stub skill.\n",
            encoding="utf-8",
        )

        if entry is not None:
            script = entry.replace("__DELAY__", repr(float(delay)))
            entry_path = directory / "run"
            entry_path.write_text(script, encoding="utf-8")
            entry_path.chmod(0o755)

        if declaration is not None:
            (directory / DECLARATION_FILENAME).write_text(
                json.dumps(declaration), encoding="utf-8"
            )

        return directory

    def declare(self, directory: Path, declaration: dict) -> None:
        """Write the deployment declaration of a skill."""
        (directory / DECLARATION_FILENAME).write_text(
            json.dumps(declaration), encoding="utf-8"
        )

    async def deploy(self, name: str, **kwargs) -> dict:
        """Run a deployment with the temporary roots."""
        kwargs.setdefault("config", self.config())
        kwargs.setdefault("operator", "alice")
        kwargs.setdefault("roots", self.roots)

        return await deploy_skill(name, **kwargs)

    def skill(self, name: str) -> object:
        """Return the discovered skill of a name."""
        found = discover_skills(self.roots)

        return next(skill for skill in found.skills if skill.name == name)


class TestPhasesAndEvents(DeploymentTestCase):
    """The six phases, their order, their events and the event limit."""

    async def test_a_successful_deployment_emits_every_phase_in_order(self) -> None:
        self.write_skill("alpha")

        result = await self.deploy("alpha")

        self.assertTrue(result["success"])
        self.assertEqual(result["phase"], "register")
        self.assertEqual(result["result"], "success")
        self.assertEqual(result["start_command"], "./run")
        self.assertIn("not enabled yet", result["reason"])

        phases = [event["phase"] for event in result["events"]]
        self.assertEqual(
            phases,
            [
                "plan",
                "plan",
                "probe",
                "probe",
                "install",
                "install",
                "smoke",
                "smoke",
                "register",
                "register",
            ],
        )
        self.assertEqual(
            [event["result"] for event in result["events"]],
            ["started", "success"] * 5,
        )
        self.assertTrue(all(event["reason"] for event in result["events"]))
        self.assertFalse(result["events_truncated"])
        self.assertIsNone(result["notice"])

    async def test_a_failed_phase_names_the_phase_and_a_readable_reason(self) -> None:
        self.write_skill("gamma", entry=None)

        result = await self.deploy("gamma")

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "smoke")
        self.assertEqual(result["result"], "failure")
        self.assertIn("run entry point", result["reason"])
        self.assertIsNone(result["start_command"])

        failures = [event for event in result["events"] if event["result"] == "failure"]
        self.assertEqual(failures[-1]["phase"], "smoke")
        self.assertIn("run entry point", failures[-1]["reason"])
        self.assertEqual(result["events"][-1]["phase"], "rollback")

    async def test_the_event_limit_stops_later_events_with_a_readable_notice(
        self,
    ) -> None:
        self.write_skill("alpha")

        result = await self.deploy("alpha", config=self.config(events=3))

        self.assertTrue(result["success"])
        self.assertEqual(len(result["events"]), 3)
        self.assertTrue(result["events_truncated"])
        self.assertIn("phase event limit of 3", result["notice"])

    async def test_a_cancelled_deployment_writes_nothing_after_the_cancel(self) -> None:
        directory = self.write_skill("epsilon")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )
        config = self.config(sources=(SOURCE,))

        async def installer(request: InstallRequest) -> InstallOutcome:
            (request.target / "half.txt").write_text("half", encoding="utf-8")
            cancel_deployment("epsilon")
            return InstallOutcome(True)

        result = await self.deploy("epsilon", config=config, installer=installer)

        self.assertFalse(result["success"])
        self.assertEqual(result["result"], "cancelled")
        self.assertEqual(result["phase"], "install")
        self.assertIn("cancelled", result["reason"])
        self.assertIsNone(result["start_command"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertEqual(
            [event["phase"] for event in result["events"][-2:]],
            ["rollback", "rollback"],
        )

    async def test_cancelling_without_a_running_deployment_reports_it(self) -> None:
        self.assertFalse(cancel_deployment("nothing"))

    async def test_a_second_deployment_of_a_running_one_is_refused(self) -> None:
        directory = self.write_skill("zeta")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )
        config = self.config(sources=(SOURCE,))
        started = asyncio.Event()

        async def slow(request: InstallRequest) -> InstallOutcome:
            started.set()
            await asyncio.sleep(5)
            return InstallOutcome(True)

        running = asyncio.ensure_future(
            self.deploy("zeta", config=config, installer=slow)
        )
        await started.wait()

        refused = await self.deploy("zeta", config=config, installer=slow)

        self.assertFalse(refused["success"])
        self.assertEqual(refused["events"], [])
        self.assertIn("already running", refused["reason"])

        cancel_deployment("zeta")
        await asyncio.wait_for(running, timeout=30)


class TestProbe(DeploymentTestCase):
    """The read-only environment and hardware probe."""

    async def test_the_probe_reports_readable_diagnostics(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {"version": 1, "platform": {"os": ["linux"], "python": "3.11"}},
        )
        skill = self.skill("alpha")
        requirements = read_requirements(skill)

        report = probe_environment(skill, requirements)

        self.assertTrue(report.satisfied)
        self.assertIsNone(report.reason)
        joined = " ".join(report.lines)
        self.assertIn("os: ", joined)
        self.assertIn("machine: ", joined)
        self.assertIn("python: ", joined)
        self.assertIn("memory: ", joined)
        self.assertIn("cpu count: ", joined)
        self.assertIn("declared capabilities: file_inputs", joined)

    async def test_the_probe_changes_nothing_in_the_running_environment(self) -> None:
        directory = self.write_skill("alpha")
        state = Path(self.temp.name) / "state"
        state.mkdir()
        (state / "cameras.json").write_text('{"front": {}}', encoding="utf-8")
        (state / "events.json").write_text("[]", encoding="utf-8")
        (state / "config.yml").write_text("cameras: {}\n", encoding="utf-8")

        environment = dict(os.environ)
        before = {path.name: path.read_bytes() for path in state.iterdir()}
        roots_before = _tree(self.user_root)

        skill = self.skill("alpha")
        probe_environment(skill, read_requirements(skill))

        self.assertEqual(dict(os.environ), environment)
        self.assertEqual(
            {path.name: path.read_bytes() for path in state.iterdir()}, before
        )
        self.assertEqual(_tree(self.user_root), roots_before)
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

    async def test_an_unmet_platform_requirement_refuses_before_the_install(
        self,
    ) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
                "platform": {"os": ["plan9"], "memory_mb": 1, "cpu_count": 1},
            },
        )
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)
            return InstallOutcome(True)

        result = await self.deploy(
            "alpha",
            config=self.config(sources=(SOURCE,)),
            installer=installer,
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "probe")
        self.assertIn("does not meet what the skill declares", result["reason"])
        self.assertIn("plan9", result["reason"])
        self.assertEqual(calls, [])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

    async def test_an_unmet_memory_requirement_is_reported(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {"version": 1, "platform": {"memory_mb": 100_000_000}},
        )
        skill = self.skill("alpha")

        report = probe_environment(skill, read_requirements(skill))

        self.assertFalse(report.satisfied)
        self.assertIn("memory", report.reason or "")


class TestSources(DeploymentTestCase):
    """The dependency source allowlist."""

    def test_the_default_configuration_refuses_every_source(self) -> None:
        settings = deployment_settings(SimpleNamespace())

        self.assertEqual(settings.allowed_sources, ())
        self.assertEqual(settings.retries, 1)
        self.assertEqual(settings.max_phase_events, 64)

    def test_an_invalid_source_is_rejected_with_a_readable_reason(self) -> None:
        for source in (
            "file:///etc/passwd",
            "/etc/passwd",
            "https://user:secret@example.invalid/simple",
            "https://example.invalid/../simple",
            "not-a-url",
        ):
            with self.subTest(source=source):
                with self.assertRaises(ValueError) as caught:
                    ChatSkillDeploymentConfig(allowed_sources=[source])

                self.assertIn("allowed_sources", str(caught.exception))

    def test_an_invalid_limit_is_rejected(self) -> None:
        for field, value in (
            ("install_timeout_seconds", 0.0),
            ("smoke_timeout_seconds", -1.0),
            ("retries", -1),
            ("retries", 6),
            ("max_phase_events", 0),
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError) as caught:
                    ChatSkillDeploymentConfig(**{field: value})

                self.assertIn(field, str(caught.exception))

    def test_the_deployment_config_is_part_of_the_skills_config(self) -> None:
        skills = ChatSkillsConfig(deployment={"enabled": True, "retries": 2})

        self.assertTrue(skills.deployment.enabled)
        self.assertEqual(skills.deployment.retries, 2)
        self.assertEqual(skills.deployment.allowed_sources, [])
        self.assertFalse(ChatSkillsConfig().deployment.enabled)

    async def test_no_allowed_source_refuses_every_dependency(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)
            return InstallOutcome(True)

        result = await self.deploy("alpha", installer=installer)

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "install")
        self.assertIn("No dependency source is allowed", result["reason"])
        self.assertIn("chat.skills.deployment.allowed_sources", result["reason"])
        self.assertEqual(calls, [])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

    async def test_a_source_outside_the_allowlist_is_refused(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [
                    {"name": "demo", "source": "https://other.invalid/simple"}
                ],
            },
        )
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)
            return InstallOutcome(True)

        result = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "install")
        self.assertIn(
            "is not in chat.skills.deployment.allowed_sources", result["reason"]
        )
        self.assertEqual(calls, [])

    async def test_an_allowed_source_is_installed(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": f"{SOURCE}/"}],
            },
        )
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)
            (request.target / "demo.txt").write_text("installed", encoding="utf-8")
            return InstallOutcome(True)

        result = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )

        self.assertTrue(result["success"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].dependencies[0].requirement, "demo")
        self.assertTrue(
            (directory / DEPLOYMENT_DIRNAME / "site" / "demo.txt").is_file()
        )

    def test_a_source_that_leaves_the_skill_directory_is_refused(self) -> None:
        for source in ("/etc/passwd", "../../etc/passwd", "https://u:p@host/simple"):
            with self.subTest(source=source):
                directory = self.write_skill("alpha")
                self.declare(
                    directory,
                    {
                        "version": 1,
                        "dependencies": [{"name": "demo", "source": source}],
                    },
                )

                with self.assertRaises(Exception) as caught:
                    read_requirements(self.skill("alpha"))

                self.assertIn("source of the dependency demo", str(caught.exception))


class TestIsolation(DeploymentTestCase):
    """The isolation of a dependency installation."""

    async def test_the_artifacts_stay_inside_the_skill_directory(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )
        targets: list[Path] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            targets.append(request.target)
            (request.target / "demo").mkdir()
            (request.target / "demo" / "__init__.py").write_text("", encoding="utf-8")
            return InstallOutcome(True)

        result = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )

        self.assertTrue(result["success"])
        self.assertEqual(targets, [directory / DEPLOYMENT_DIRNAME / "site"])
        self.assertTrue(
            (directory / DEPLOYMENT_DIRNAME / "site" / "demo" / "__init__.py").is_file()
        )
        self.assertEqual(
            _tree(self.builtin_root),
            [],
            "the builtin root must stay untouched",
        )
        self.assertEqual(
            sorted(path.name for path in self.user_root.iterdir()),
            ["alpha"],
        )

    async def test_the_running_interpreter_and_its_packages_are_untouched(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )
        purelib = Path(sysconfig.get_paths()["purelib"])
        packages_before = sorted(entry.name for entry in purelib.iterdir())
        path_before = list(sys.path)

        async def installer(request: InstallRequest) -> InstallOutcome:
            (request.target / "demo").mkdir()
            (request.target / "demo" / "__init__.py").write_text("", encoding="utf-8")
            return InstallOutcome(True)

        result = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )

        self.assertTrue(result["success"])
        self.assertEqual(
            sorted(entry.name for entry in purelib.iterdir()), packages_before
        )
        self.assertEqual(list(sys.path), path_before)
        self.assertTrue((directory / DEPLOYMENT_DIRNAME / "site" / "demo").is_dir())

    async def test_the_installer_environment_carries_no_token(self) -> None:
        with patch.dict(
            os.environ,
            {"FRIGATE_RUN_TOKEN": "run-token", "CAMERA_PASSWORD": "secret"},
        ):
            environment = _child_environment()

        self.assertEqual(set(environment) - set(ENV_ALLOWLIST), set())
        self.assertNotIn("FRIGATE_RUN_TOKEN", environment)
        self.assertNotIn("CAMERA_PASSWORD", environment)

    async def test_the_deployment_never_opens_the_config_root_or_the_database(
        self,
    ) -> None:
        self.write_skill("alpha")
        base = Path(self.temp.name)
        config_root = base / "config"
        config_root.mkdir()
        (config_root / "config.yml").write_text("cameras: {}\n", encoding="utf-8")
        database = base / "myVision.db"
        database.write_bytes(b"database")
        credentials = base / "credentials.json"
        credentials.write_text('{"token": "secret"}', encoding="utf-8")

        opened: list[str] = []
        real_open = io.open

        def recording_open(file, *args, **kwargs):
            opened.append(str(file))
            return real_open(file, *args, **kwargs)

        with patch("io.open", recording_open):
            result = await self.deploy("alpha")

        self.assertTrue(result["success"])

        forbidden = (config_root, database, credentials)
        touched = [
            path
            for path in opened
            if any(
                path == str(item) or path.startswith(f"{item}{os.sep}")
                for item in forbidden
            )
        ]
        self.assertEqual(touched, [])

        inside = [path for path in opened if path.startswith(f"{base}{os.sep}")]
        self.assertTrue(inside)
        self.assertTrue(
            all(
                path.startswith(f"{self.user_root}{os.sep}")
                or path.startswith(f"{self.builtin_root}{os.sep}")
                for path in inside
            ),
            inside,
        )


class TestSmoke(DeploymentTestCase):
    """The smoke test and the availability decision."""

    async def test_a_passing_smoke_test_registers_the_skill(self) -> None:
        directory = self.write_skill("alpha")

        result = await self.deploy("alpha")

        self.assertTrue(result["success"])
        registry = directory / DEPLOYMENT_DIRNAME / REGISTRY_FILENAME
        self.assertTrue(registry.is_file())

        document = json.loads(registry.read_text(encoding="utf-8"))
        self.assertEqual(document["start_command"], "./run")
        self.assertEqual(document["phase"], "register")
        self.assertEqual(document["result"], "success")

        status = deployment_status(self.skill("alpha"))
        self.assertEqual(status["result"], "success")
        self.assertEqual(status["start_command"], "./run")

    async def test_a_failing_smoke_test_does_not_register_the_skill(self) -> None:
        directory = self.write_skill("alpha", entry=BROKEN_SCRIPT)

        result = await self.deploy("alpha")

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "smoke")
        self.assertIn("smoke test failed", result["reason"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

        status = deployment_status(self.skill("alpha"))
        self.assertEqual(status["result"], "failure")
        self.assertIsNone(status["start_command"])

    async def test_a_smoke_test_that_times_out_does_not_register_the_skill(
        self,
    ) -> None:
        directory = self.write_skill("alpha", delay=5.0)

        result = await self.deploy("alpha", config=self.config(smoke=0.5))

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "smoke")
        self.assertIn("did not become ready within 0.5 seconds", result["reason"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertIsNone(deployment_status(self.skill("alpha"))["start_command"])

    async def test_the_smoke_test_changes_no_frigate_state(self) -> None:
        directory = self.write_skill("alpha")
        state = Path(self.temp.name) / "state"
        state.mkdir()
        (state / "cameras.json").write_text('{"front": {}}', encoding="utf-8")
        (state / "events.json").write_text("[]", encoding="utf-8")
        (state / "exports.json").write_text("[]", encoding="utf-8")
        (state / "config.yml").write_text("cameras: {}\n", encoding="utf-8")
        before = {path.name: path.read_bytes() for path in state.iterdir()}

        result = await self.deploy("alpha")

        self.assertTrue(result["success"])
        self.assertEqual(
            {path.name: path.read_bytes() for path in state.iterdir()}, before
        )
        self.assertEqual(
            _tree(directory),
            [".deploy", f".deploy/{REGISTRY_FILENAME}", SKILL_FILENAME, "run"],
        )


class TestRegistryWriteBack(DeploymentTestCase):
    """The registry write that goes through the existing skill store."""

    def test_the_registry_is_written_and_the_skill_still_loads(self) -> None:
        directory = self.write_skill("alpha")
        document = json.dumps({"version": 1, "start_command": "./run"}) + "\n"

        written = write_skill_registry(
            "alpha",
            document,
            user_root=self.user_root,
            builtin_root=self.builtin_root,
        )

        self.assertEqual(written.name, "alpha")
        self.assertGreater(written.size, 0)
        self.assertEqual(written.size, written.path.stat().st_size)
        self.assertEqual(
            written.path,
            directory / DEPLOYMENT_DIRNAME / REGISTRY_FILENAME,
        )
        self.assertEqual(
            read_skill_registry("alpha", user_root=self.user_root),
            {"version": 1, "start_command": "./run"},
        )
        self.assertEqual(discover_skills(self.roots).names(), ["alpha"])

    def test_a_failed_write_keeps_the_previous_registry(self) -> None:
        directory = self.write_skill("alpha")
        document = json.dumps({"version": 1, "start_command": "./run"}) + "\n"
        write_skill_registry(
            "alpha",
            document,
            user_root=self.user_root,
            builtin_root=self.builtin_root,
        )
        registry = directory / DEPLOYMENT_DIRNAME / REGISTRY_FILENAME
        before = registry.read_bytes()

        with patch(
            "myVision.genai.agent_skill_store.os.replace",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(SkillStoreError) as caught:
                write_skill_registry(
                    "alpha",
                    json.dumps({"version": 1, "start_command": "./other"}) + "\n",
                    user_root=self.user_root,
                    builtin_root=self.builtin_root,
                )

        self.assertEqual(caught.exception.field, "registry")
        self.assertEqual(registry.read_bytes(), before)
        self.assertEqual(
            sorted(path.name for path in (directory / DEPLOYMENT_DIRNAME).iterdir()),
            [REGISTRY_FILENAME],
        )

    def test_a_failed_first_write_leaves_no_temporary_file_or_empty_directory(
        self,
    ) -> None:
        directory = self.write_skill("alpha")

        with patch(
            "myVision.genai.agent_skill_store.os.replace",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(SkillStoreError):
                write_skill_registry(
                    "alpha",
                    json.dumps({"version": 1}) + "\n",
                    user_root=self.user_root,
                    builtin_root=self.builtin_root,
                )

        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertEqual(
            sorted(path.name for path in directory.iterdir()),
            [SKILL_FILENAME, "run"],
        )

    def test_invalid_registry_content_is_refused(self) -> None:
        self.write_skill("alpha")

        for document in (
            None,
            42,
            "#!/usr/bin/env python3\n",
            "capabilities:\n  - file_inputs\n",
            "x" * (SKILL_BODY_MAX_BYTES + 1),
        ):
            with self.subTest(document=document):
                with self.assertRaises(SkillStoreError) as caught:
                    write_skill_registry(
                        "alpha",
                        document,
                        user_root=self.user_root,
                        builtin_root=self.builtin_root,
                    )

                self.assertEqual(caught.exception.field, "registry")

        self.assertFalse((self.user_root / "alpha" / DEPLOYMENT_DIRNAME).exists())

    def test_the_registry_of_a_missing_or_builtin_skill_is_refused(self) -> None:
        self.write_skill("shipped", root=self.builtin_root)
        builtin_before = _tree(self.builtin_root)

        with self.assertRaises(SkillStoreError) as missing:
            write_skill_registry(
                "absent",
                json.dumps({"version": 1}) + "\n",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        self.assertEqual(missing.exception.code, "not_found")

        with self.assertRaises(SkillStoreError) as builtin:
            write_skill_registry(
                "shipped",
                json.dumps({"version": 1}) + "\n",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        self.assertEqual(builtin.exception.code, "builtin_readonly")
        self.assertEqual(_tree(self.builtin_root), builtin_before)
        self.assertEqual(_tree(self.user_root), [])

    def test_a_registry_path_that_leaves_the_root_is_refused(self) -> None:
        directory = self.write_skill("alpha")
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (directory / DEPLOYMENT_DIRNAME).symlink_to(outside, target_is_directory=True)

        with self.assertRaises(SkillStoreError) as caught:
            registry_path(self.user_root, "alpha")

        self.assertEqual(caught.exception.field, "name")

        with self.assertRaises(SkillStoreError):
            write_skill_registry(
                "alpha",
                json.dumps({"version": 1}) + "\n",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        self.assertEqual(_tree(outside), [])

    async def test_a_builtin_skill_is_never_deployed(self) -> None:
        directory = self.write_skill("shipped", root=self.builtin_root)
        before = _tree(self.builtin_root)

        result = await self.deploy("shipped")

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "plan")
        self.assertIn("read-only", result["reason"])
        self.assertEqual(_tree(self.builtin_root), before)
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())


class TestRetryAndRollback(DeploymentTestCase):
    """The limited retries and the rollback of everything a deployment wrote."""

    def declared(self, name: str = "alpha") -> Path:
        """Write a skill that declares one dependency and return its directory."""
        directory = self.write_skill(name)
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )

        return directory

    async def test_a_recoverable_install_failure_is_retried(self) -> None:
        directory = self.declared()
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)

            if len(calls) == 1:
                (request.target / "half.txt").write_text("half", encoding="utf-8")
                return InstallOutcome(False, output="ERROR: connection reset by peer")

            (request.target / "demo.txt").write_text("installed", encoding="utf-8")
            return InstallOutcome(True)

        result = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )

        self.assertTrue(result["success"])
        self.assertEqual(len(calls), 2)
        failures = [
            event
            for event in result["events"]
            if event["phase"] == "install" and event["result"] == "failure"
        ]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["attempt"], 1)
        self.assertIn("Retrying (2 of 2)", failures[0]["reason"])
        self.assertEqual(
            [
                event["attempt"]
                for event in result["events"]
                if event["phase"] == "smoke"
            ],
            [1, 1],
        )
        self.assertTrue(
            (directory / DEPLOYMENT_DIRNAME / "site" / "demo.txt").is_file()
        )

    async def test_an_unrecoverable_install_failure_is_not_retried(self) -> None:
        directory = self.declared()
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)
            (request.target / "half.txt").write_text("half", encoding="utf-8")
            return InstallOutcome(
                False, output="ERROR: No matching distribution found for demo"
            )

        result = await self.deploy(
            "alpha",
            config=self.config(sources=(SOURCE,), retries=3),
            installer=installer,
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "install")
        self.assertEqual(result["result"], "failure")
        self.assertIn("not recoverable", result["reason"])
        self.assertEqual(len(calls), 1)
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertEqual(
            sorted(path.name for path in directory.iterdir()),
            [SKILL_FILENAME, DECLARATION_FILENAME, "run"],
        )
        self.assertEqual(
            [event["phase"] for event in result["events"][-2:]],
            ["rollback", "rollback"],
        )
        self.assertIsNone(deployment_status(self.skill("alpha"))["start_command"])

    async def test_the_retry_limit_ends_the_deployment_with_a_rollback(self) -> None:
        directory = self.declared()
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)
            (request.target / "half.txt").write_text("half", encoding="utf-8")
            return InstallOutcome(False, output="ERROR: the connection timed out")

        result = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "install")
        self.assertIn("retry limit of 1", result["reason"])
        self.assertEqual(len(calls), 2)
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertIsNone(deployment_status(self.skill("alpha"))["start_command"])

    async def test_a_timed_out_install_is_retried_until_the_limit(self) -> None:
        directory = self.declared()
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)
            (request.target / "half.txt").write_text("half", encoding="utf-8")
            return InstallOutcome(False, output="", timed_out=True)

        result = await self.deploy(
            "alpha",
            config=self.config(sources=(SOURCE,), retries=2),
            installer=installer,
        )

        self.assertFalse(result["success"])
        self.assertEqual(len(calls), 3)
        self.assertIn("timed out", result["reason"])
        self.assertIn("retry limit of 2", result["reason"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

    async def test_a_failed_redeployment_restores_the_previous_installation(
        self,
    ) -> None:
        directory = self.declared()

        async def installer(request: InstallRequest) -> InstallOutcome:
            (request.target / "demo.txt").write_text(request.name, encoding="utf-8")
            return InstallOutcome(True)

        first = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )
        self.assertTrue(first["success"])

        deployed = directory / DEPLOYMENT_DIRNAME
        registry = deployed / REGISTRY_FILENAME
        registry_before = registry.read_bytes()

        async def failing(request: InstallRequest) -> InstallOutcome:
            (request.target / "half.txt").write_text("half", encoding="utf-8")
            return InstallOutcome(
                False, output="ERROR: No matching distribution found for demo"
            )

        second = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=failing
        )

        self.assertFalse(second["success"])
        self.assertEqual(second["phase"], "install")
        self.assertEqual(registry.read_bytes(), registry_before)
        self.assertEqual(
            sorted(path.name for path in deployed.iterdir()),
            [REGISTRY_FILENAME, "site"],
        )
        self.assertEqual(
            (deployed / "site" / "demo.txt").read_text(encoding="utf-8"), "alpha"
        )
        self.assertEqual(
            [event["phase"] for event in second["events"][-2:]],
            ["rollback", "rollback"],
        )

    async def test_a_failed_registry_write_restores_the_previous_deployment(
        self,
    ) -> None:
        directory = self.declared()

        async def installer(request: InstallRequest) -> InstallOutcome:
            (request.target / "demo.txt").write_text(request.name, encoding="utf-8")
            return InstallOutcome(True)

        first = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )
        self.assertTrue(first["success"])

        deployed = directory / DEPLOYMENT_DIRNAME
        registry = deployed / REGISTRY_FILENAME
        registry_before = registry.read_bytes()

        async def second_installer(request: InstallRequest) -> InstallOutcome:
            (request.target / "half.txt").write_text("half", encoding="utf-8")
            return InstallOutcome(True)

        with patch(
            "myVision.genai.skill_deployment.write_skill_registry",
            side_effect=SkillStoreError(
                "Could not write registry.json: disk full",
                code="write_failed",
                field="registry",
            ),
        ):
            second = await self.deploy(
                "alpha",
                config=self.config(sources=(SOURCE,)),
                installer=second_installer,
            )

        self.assertFalse(second["success"])
        self.assertEqual(second["phase"], "register")
        self.assertIn("registry could not be written", second["reason"])
        self.assertEqual(registry.read_bytes(), registry_before)
        self.assertEqual(
            sorted(path.name for path in deployed.iterdir()),
            [REGISTRY_FILENAME, "site"],
        )
        self.assertEqual(
            (deployed / "site" / "demo.txt").read_text(encoding="utf-8"), "alpha"
        )

    async def test_cancelling_the_smoke_test_rolls_back(self) -> None:
        directory = self.declared()
        cancelled: list[str] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            (request.target / "demo.txt").write_text("installed", encoding="utf-8")
            return InstallOutcome(True)

        def sink(event) -> None:
            if event.phase == "smoke" and event.result == "started":
                cancelled.append(cancel_deployment("alpha") and "yes")

        result = await self.deploy(
            "alpha",
            config=self.config(sources=(SOURCE,)),
            installer=installer,
            sink=sink,
        )

        self.assertEqual(cancelled, ["yes"])
        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "smoke")
        self.assertEqual(result["result"], "cancelled")
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertIsNone(deployment_status(self.skill("alpha"))["start_command"])


class TestPathContainment(DeploymentTestCase):
    """The paths a deployment may read and write."""

    async def test_a_deployment_directory_that_leaves_the_root_is_refused(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (directory / DEPLOYMENT_DIRNAME).symlink_to(outside, target_is_directory=True)
        calls: list[InstallRequest] = []

        async def installer(request: InstallRequest) -> InstallOutcome:
            calls.append(request)
            return InstallOutcome(True)

        result = await self.deploy(
            "alpha", config=self.config(sources=(SOURCE,)), installer=installer
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "install")
        self.assertIn("resolves outside the user skills root", result["reason"])
        self.assertEqual(calls, [])
        self.assertEqual(_tree(outside), [])
        self.assertEqual(
            [event["phase"] for event in result["events"][-2:]],
            ["rollback", "rollback"],
        )

    async def test_a_declaration_that_leaves_the_skill_directory_is_refused(
        self,
    ) -> None:
        directory = self.write_skill("alpha")
        outside = Path(self.temp.name) / DECLARATION_FILENAME
        outside.write_text(
            json.dumps(
                {
                    "version": 1,
                    "dependencies": [{"name": "demo", "source": SOURCE}],
                }
            ),
            encoding="utf-8",
        )
        (directory / DECLARATION_FILENAME).symlink_to(outside)
        before = _tree(self.user_root)

        result = await self.deploy("alpha", config=self.config(sources=(SOURCE,)))

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "plan")
        self.assertIn("resolves outside the skill directory", result["reason"])
        self.assertEqual(_tree(self.user_root), before)
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

    async def test_a_name_that_is_not_a_directory_name_is_refused(self) -> None:
        self.write_skill("alpha")

        for name in (
            "../alpha",
            "/etc/passwd",
            "alpha/../alpha",
            ".hidden",
            "",
            None,
            "a" * 65,
            "alpha beta",
        ):
            with self.subTest(name=name):
                result = await self.deploy(name)

                self.assertFalse(result["success"])
                self.assertEqual(result["phase"], "plan")
                self.assertEqual(result["result"], "failure")
                self.assertTrue(result["reason"])
                self.assertFalse(
                    (self.user_root / "alpha" / DEPLOYMENT_DIRNAME).exists()
                )
                self.assertEqual(_tree(self.builtin_root), [])

    async def test_a_declaration_with_an_unknown_field_is_refused(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
                "entry_point": "/bin/sh",
            },
        )

        result = await self.deploy("alpha", config=self.config(sources=(SOURCE,)))

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "plan")
        self.assertIn("unknown fields: entry_point", result["reason"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())


class TestContractBoundary(DeploymentTestCase):
    """A deployment that never goes around the executable skill contract."""

    async def test_a_skill_without_a_capability_declaration_is_refused(self) -> None:
        directory = self.write_skill("prompt-only", capabilities=())
        before = (directory / SKILL_FILENAME).read_text(encoding="utf-8")

        result = await self.deploy("prompt-only")

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "plan")
        self.assertIn("declares no runtime capability", result["reason"])
        self.assertEqual(
            (directory / SKILL_FILENAME).read_text(encoding="utf-8"), before
        )
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertEqual(self.skill("prompt-only").kind, "prompt")

    async def test_a_declaration_that_rewrites_capabilities_is_refused(self) -> None:
        directory = self.write_skill("alpha")
        before = (directory / SKILL_FILENAME).read_text(encoding="utf-8")
        self.declare(
            directory,
            {
                "version": 1,
                "capabilities": ["camera_control"],
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )

        result = await self.deploy("alpha", config=self.config(sources=(SOURCE,)))

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "plan")
        self.assertIn("must not declare capabilities", result["reason"])
        self.assertEqual(
            (directory / SKILL_FILENAME).read_text(encoding="utf-8"), before
        )
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertEqual(self.skill("alpha").capabilities, ("file_inputs",))

    async def test_a_successful_deployment_keeps_the_capability_declaration(
        self,
    ) -> None:
        directory = self.write_skill("alpha")
        before = (directory / SKILL_FILENAME).read_text(encoding="utf-8")

        result = await self.deploy("alpha")

        self.assertTrue(result["success"])
        self.assertEqual(
            (directory / SKILL_FILENAME).read_text(encoding="utf-8"), before
        )
        self.assertEqual(self.skill("alpha").capabilities, ("file_inputs",))

        document = json.loads(
            (directory / DEPLOYMENT_DIRNAME / REGISTRY_FILENAME).read_text(
                encoding="utf-8"
            )
        )
        self.assertNotIn("capabilities", document)
        self.assertEqual(
            sorted(path.name for path in directory.iterdir()),
            [DEPLOYMENT_DIRNAME, SKILL_FILENAME, "run"],
        )

    async def test_a_deployment_is_refused_when_the_runtime_is_unavailable(
        self,
    ) -> None:
        directory = self.write_skill("alpha")

        with patch(
            "myVision.genai.skill_deployment._runtime_modules", return_value=None
        ):
            result = await self.deploy("alpha")

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "plan")
        self.assertIn("executable skill runtime is not available", result["reason"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertIsNone(deployment_status(self.skill("alpha"))["start_command"])

    async def test_a_deployment_is_refused_when_the_runtime_is_off(self) -> None:
        directory = self.write_skill("alpha")

        result = await self.deploy("alpha", config=self.config(runtime=False))

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "plan")
        self.assertIn("chat.skills.runtime.enabled", result["reason"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertIsNone(deployment_status(self.skill("alpha"))["start_command"])

    async def test_a_deployment_is_refused_when_deployment_is_disabled(self) -> None:
        directory = self.write_skill("alpha")

        result = await self.deploy("alpha", config=self.config(enabled=False))

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "plan")
        self.assertIn("chat.skills.deployment.enabled", result["reason"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())


class TestToolPermissions(DeploymentTestCase):
    """The deployment entry as a write tool of the existing chat registry."""

    async def test_a_non_admin_is_refused_and_nothing_is_written(self) -> None:
        directory = self.write_skill("alpha")

        with self.temporary_roots():
            result = await _execute_tool_internal(
                DEPLOYMENT_TOOL_NAME,
                {"name": "alpha"},
                self.request(role="viewer"),
                [],
            )

        self.assertEqual(
            result, {"error": "Admin privileges required to deploy skills."}
        )
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

    async def test_an_admin_deploys_through_the_registry(self) -> None:
        directory = self.write_skill("alpha")

        with self.temporary_roots():
            result = await _execute_tool_internal(
                DEPLOYMENT_TOOL_NAME, {"name": "alpha"}, self.request(), []
            )

        self.assertTrue(result["success"])
        self.assertEqual(result["action"], "deploy")
        self.assertEqual(result["phase"], "register")
        self.assertEqual(result["start_command"], "./run")
        self.assertTrue((directory / DEPLOYMENT_DIRNAME / REGISTRY_FILENAME).is_file())

    async def test_an_unsupported_argument_is_refused_and_audited(self) -> None:
        directory = self.write_skill("alpha")

        with self.temporary_roots():
            with self.assertLogs(
                "myVision.genai.agent_skill_store", level="WARNING"
            ) as logs:
                result = await _execute_tool_internal(
                    DEPLOYMENT_TOOL_NAME,
                    {"name": "alpha", "body": "The body of the stub skill."},
                    self.request(),
                    [],
                )

        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "unsupported_argument")
        self.assertEqual(result["field"], "body")
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertTrue(
            any(
                "action=deploy" in line
                and "name=alpha" in line
                and "phase=plan" in line
                for line in logs.output
            ),
            logs.output,
        )

    async def test_an_unknown_action_is_refused(self) -> None:
        directory = self.write_skill("alpha")

        with self.temporary_roots():
            result = await _execute_tool_internal(
                DEPLOYMENT_TOOL_NAME,
                {"name": "alpha", "action": "delete"},
                self.request(),
                [],
            )

        self.assertEqual(
            result, {"error": "The action must be one of: deploy, cancel."}
        )
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

    async def test_a_direct_call_is_refused_while_deployment_is_off(self) -> None:
        directory = self.write_skill("alpha")
        config = self.config(enabled=False)

        with self.temporary_roots():
            result = await _execute_tool_internal(
                DEPLOYMENT_TOOL_NAME,
                {"name": "alpha"},
                self.request(config=config),
                [],
            )
            offered = tool_definitions_for_config(config)
            write_tools = write_tool_names_for_config(config)

        self.assertEqual(result, {"error": DEPLOYMENT_DISABLED_REASON})
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())
        self.assertNotIn(
            DEPLOYMENT_TOOL_NAME, {tool["function"]["name"] for tool in offered}
        )
        self.assertNotIn(DEPLOYMENT_TOOL_NAME, write_tools)

    async def test_the_tool_is_offered_as_a_write_tool_when_enabled(self) -> None:
        self.write_skill("alpha")
        config = self.config()

        with self.temporary_roots():
            offered = tool_definitions_for_config(config)
            write_tools = write_tool_names_for_config(config)

        self.assertIn(DEPLOYMENT_TOOL_NAME, write_tools)
        definition = next(
            tool for tool in offered if tool["function"]["name"] == DEPLOYMENT_TOOL_NAME
        )
        self.assertEqual(definition["access"], "write")
        self.assertEqual(
            sorted(definition["function"]["parameters"]["properties"]),
            ["action", "name"],
        )

    def test_a_readonly_run_does_not_see_the_tool(self) -> None:
        specs = build_tool_specs(skill_deployment_enabled=True)
        spec = next(spec for spec in specs if spec.name == DEPLOYMENT_TOOL_NAME)

        self.assertNotIn(
            DEPLOYMENT_TOOL_NAME,
            {entry.name for entry in exposed_tool_specs(specs, READONLY_MODE)},
        )
        self.assertIn(
            DEPLOYMENT_TOOL_NAME,
            {entry.name for entry in exposed_tool_specs(specs, FULL_MODE)},
        )
        self.assertEqual(gate_tool_call(spec, READONLY_MODE), "denied")
        self.assertEqual(gate_tool_call(spec, FULL_MODE), "needs_approval")
        self.assertEqual(
            gate_tool_call(spec, FULL_MODE, always_allowed=True), "approved"
        )

    async def test_a_pending_call_pauses_and_a_rejection_writes_nothing(self) -> None:
        directory = self.write_skill("alpha")
        pending = [
            {
                "id": "call-1",
                "name": DEPLOYMENT_TOOL_NAME,
                "arguments": {"name": "alpha"},
            }
        ]
        write_tools = {DEPLOYMENT_TOOL_NAME}

        awaiting = _tool_calls_awaiting_approval(
            pending, ChatCompletionRequest(), write_tools
        )
        self.assertEqual(awaiting, pending)

        with self.temporary_roots():
            calls, results, extra = await _execute_pending_tools(
                pending, self.request(), [], decisions={"call-1": "reject"}
            )

        self.assertEqual(calls[0].name, DEPLOYMENT_TOOL_NAME)
        self.assertEqual(json.loads(results[0]["content"]), TOOL_REJECTED_RESULT)
        self.assertIn("deploy skill", extra[0]["content"][0]["text"])
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())

    async def test_an_approved_call_runs_the_deployment(self) -> None:
        directory = self.write_skill("alpha")
        pending = [
            {
                "id": "call-1",
                "name": DEPLOYMENT_TOOL_NAME,
                "arguments": {"name": "alpha"},
            }
        ]

        with self.temporary_roots():
            _calls, results, _extra = await _execute_pending_tools(
                pending, self.request(), [], decisions={"call-1": "approve"}
            )

        result = json.loads(results[0]["content"])
        self.assertTrue(result["success"])
        self.assertTrue((directory / DEPLOYMENT_DIRNAME / REGISTRY_FILENAME).is_file())

    async def test_an_always_allowed_call_still_checks_the_role(self) -> None:
        directory = self.write_skill("alpha")
        policy = AlwaysAllowPolicy(Path(self.temp.name) / "always_allow.json")
        policy.allow("alice", DEPLOYMENT_TOOL_NAME)
        config = self.config()
        config.networking = SimpleNamespace(listen=SimpleNamespace(internal_port=5000))
        client = TestClient(
            create_mcp_app(
                SimpleNamespace(frigate_config=config),
                OctKey.import_key(b"a" * 64),
                always_allow=policy,
            )
        )
        token = create_run_token(
            OctKey.import_key(b"a" * 64),
            run_id="run-viewer",
            user="alice",
            role="viewer",
            cameras=("front",),
            mode=FULL_MODE,
        )
        headers = {"Authorization": f"Bearer {token}"}

        with self.temporary_roots():
            response = client.post(
                MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": DEPLOYMENT_TOOL_NAME,
                        "arguments": {"name": "alpha"},
                    },
                },
                headers=headers,
            )

        payload = response.json()
        self.assertNotIn("error", payload, payload)
        self.assertTrue(payload["result"]["isError"])
        self.assertEqual(
            json.loads(payload["result"]["content"][0]["text"]),
            {"error": "Admin privileges required to deploy skills."},
        )
        self.assertFalse((directory / DEPLOYMENT_DIRNAME).exists())


class TestAudit(DeploymentTestCase):
    """What a deployment writes into the audit log."""

    async def test_a_successful_deployment_is_audited_with_its_size(self) -> None:
        directory = self.write_skill("alpha")

        with self.assertLogs(level="INFO") as logs:
            result = await self.deploy("alpha")

        self.assertTrue(result["success"])
        lines = [record.getMessage() for record in logs.records]
        size = (directory / DEPLOYMENT_DIRNAME / REGISTRY_FILENAME).stat().st_size
        write_back = [
            line for line in lines if "action=deploy_write_back name=alpha" in line
        ]
        self.assertEqual(len(write_back), 1)
        self.assertIn("operator=alice", write_back[0])
        self.assertIn("phase=register", write_back[0])
        self.assertIn("result=success", write_back[0])
        self.assertIn(f"body_bytes={size}", write_back[0])

        final = [line for line in lines if "action=deploy name=alpha" in line]
        self.assertEqual(len(final), 1)
        self.assertIn("phase=register", final[0])
        self.assertIn("result=success", final[0])
        self.assertIn(f"body_bytes={size}", final[0])

        joined = "\n".join(lines)
        self.assertNotIn("The body of the stub skill.", joined)
        self.assertNotIn("A stub skill named alpha.", joined)
        self.assertNotIn(str(self.user_root), joined)

    async def test_a_failed_deployment_is_audited_with_a_readable_reason(self) -> None:
        self.write_skill("alpha", entry=BROKEN_SCRIPT)

        with self.assertLogs(level="WARNING") as logs:
            result = await self.deploy("alpha")

        self.assertFalse(result["success"])
        lines = [record.getMessage() for record in logs.records]
        failures = [
            line
            for line in lines
            if "action=deploy name=alpha" in line and "result=failure" in line
        ]
        self.assertEqual(len(failures), 1)
        self.assertIn("operator=alice", failures[0])
        self.assertIn("phase=smoke", failures[0])
        self.assertIn("reason=The smoke test failed", failures[0])

    async def test_a_cancelled_deployment_is_audited_as_cancelled(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )

        async def installer(request: InstallRequest) -> InstallOutcome:
            return InstallOutcome(True)

        def sink(event) -> None:
            if event.phase == "install" and event.result == "started":
                cancel_deployment("alpha")

        with self.assertLogs(level="WARNING") as logs:
            result = await self.deploy(
                "alpha",
                config=self.config(sources=(SOURCE,)),
                installer=installer,
                sink=sink,
            )

        self.assertEqual(result["result"], "cancelled")
        lines = [record.getMessage() for record in logs.records]
        cancelled = [
            line
            for line in lines
            if "action=deploy name=alpha" in line and "result=cancelled" in line
        ]
        self.assertEqual(len(cancelled), 1)
        self.assertIn("operator=alice", cancelled[0])
        self.assertIn("phase=install", cancelled[0])
        self.assertIn("reason=The deployment was cancelled", cancelled[0])

    async def test_no_secret_or_credentialed_source_reaches_a_log_or_a_result(
        self,
    ) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )

        async def installer(request: InstallRequest) -> InstallOutcome:
            (request.target / "half.txt").write_text("half", encoding="utf-8")
            return InstallOutcome(
                False,
                output=(
                    "ERROR: could not fetch "
                    "https://user:super-secret@example.invalid/simple with "
                    "token=abc123"
                ),
            )

        with self.assertLogs(level="INFO") as logs:
            result = await self.deploy(
                "alpha", config=self.config(sources=(SOURCE,)), installer=installer
            )

        self.assertFalse(result["success"])
        self.assertEqual(result["phase"], "install")
        joined = "\n".join(record.getMessage() for record in logs.records)
        self.assertIn("reason=The dependency installation failed", joined)
        self.assertIn("https://***@example.invalid/simple", result["reason"])

        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [
                    {
                        "name": "demo",
                        "source": "https://user:super-secret@example.invalid/simple",
                    }
                ],
            },
        )

        with self.assertLogs(level="INFO") as refused_logs:
            refused = await self.deploy("alpha", config=self.config(sources=(SOURCE,)))

        self.assertFalse(refused["success"])
        self.assertEqual(refused["phase"], "plan")
        self.assertIn("must not carry credentials", refused["reason"])

        for text in (
            joined,
            json.dumps(result),
            "\n".join(record.getMessage() for record in refused_logs.records),
            json.dumps(refused),
        ):
            self.assertNotIn("super-secret", text)
            self.assertNotIn("abc123", text)
            self.assertNotIn("user:", text)
            self.assertNotIn("The body of the stub skill.", text)
            self.assertNotIn("A stub skill named alpha.", text)
            self.assertNotIn(str(self.user_root), text)


class TestEnabledList(DeploymentTestCase):
    """The enabled skill list stays what the operator made of it."""

    async def test_a_deployment_never_changes_the_enabled_list(self) -> None:
        self.write_skill("alpha")
        self.write_skill("beta", entry=BROKEN_SCRIPT)
        gamma = self.write_skill("gamma")
        self.declare(
            gamma,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )
        config = self.config(sources=(SOURCE,), enabled_skills=("other",))
        written = Mock(side_effect=AssertionError("the enabled list was written"))

        with self.temporary_roots():
            with patch("myVision.api.chat._write_enabled_skill_list", written):
                deployed = await _execute_tool_internal(
                    DEPLOYMENT_TOOL_NAME,
                    {"name": "alpha"},
                    self.request(config=config),
                    [],
                )
                failed = await _execute_tool_internal(
                    DEPLOYMENT_TOOL_NAME,
                    {"name": "beta"},
                    self.request(config=config),
                    [],
                )

                started = asyncio.Event()

                async def slow(request: InstallRequest) -> InstallOutcome:
                    started.set()
                    await asyncio.sleep(1)
                    return InstallOutcome(True)

                running = asyncio.ensure_future(
                    deploy_skill(
                        "gamma",
                        config=config,
                        operator="alice",
                        roots=self.roots,
                        installer=slow,
                    )
                )
                await started.wait()
                cancelled = await _execute_tool_internal(
                    DEPLOYMENT_TOOL_NAME,
                    {"name": "gamma", "action": "cancel"},
                    self.request(config=config),
                    [],
                )
                rolled_back = await asyncio.wait_for(running, timeout=30)

        self.assertTrue(deployed["success"])
        self.assertFalse(failed["success"])
        self.assertTrue(cancelled["success"])
        self.assertEqual(cancelled["result"], "cancelled")
        self.assertEqual(rolled_back["result"], "cancelled")
        self.assertEqual(config.chat.skills.enabled, ["other"])
        self.assertFalse((gamma / DEPLOYMENT_DIRNAME).exists())
        written.assert_not_called()

    async def test_creating_and_deleting_a_skill_still_changes_the_enabled_list(
        self,
    ) -> None:
        config = self.config(enabled_skills=("other",))
        request = self.request(config=config)
        writes: list[list[str]] = []

        def apply_config(request, body) -> JSONResponse:
            values = body.config_data["chat"]["skills"]["enabled"]
            request.app.frigate_config.chat.skills.enabled = list(values)
            writes.append(list(values))
            return JSONResponse(content={"success": True}, status_code=200)

        with self.temporary_roots():
            with patch("myVision.api.chat.apply_config_set", apply_config):
                created = await _execute_create_skill(
                    request,
                    {
                        "name": "fresh",
                        "description": "A fresh skill.",
                        "body": "Do the thing.",
                    },
                    [],
                )
                deleted = await _execute_delete_skill(request, {"name": "fresh"}, [])

        self.assertTrue(created["success"])
        self.assertTrue(created["enabled"])
        self.assertTrue(deleted["success"])
        self.assertFalse(deleted["enabled"])
        self.assertEqual(writes, [["other", "fresh"], ["other"]])
        self.assertEqual(config.chat.skills.enabled, ["other"])
        self.assertFalse((self.user_root / "fresh").exists())


class TestMcpRunModes(DeploymentTestCase):
    """The deployment tool in the runs the MCP endpoint serves."""

    def setUp(self) -> None:
        super().setUp()
        self.directory = self.write_skill("alpha")
        config = self.config()
        config.networking = SimpleNamespace(listen=SimpleNamespace(internal_port=5000))
        self.key = OctKey.import_key(b"a" * 64)
        self.client = TestClient(
            create_mcp_app(SimpleNamespace(frigate_config=config), self.key)
        )

    def rpc(
        self,
        method: str,
        params: dict | None = None,
        *,
        mode: str,
        role: str = "admin",
        request_id: int = 1,
    ) -> dict:
        """Send one JSON-RPC request with a run token of the given mode."""
        token = create_run_token(
            self.key,
            run_id=f"run-{mode}-{role}",
            user="alice",
            role=role,
            cameras=("front",),
            mode=mode,
        )
        body: dict = {"jsonrpc": "2.0", "id": request_id, "method": method}

        if params is not None:
            body["params"] = params

        response = self.client.post(
            MCP_PATH, json=body, headers={"Authorization": f"Bearer {token}"}
        )

        return response.json()

    def test_a_readonly_run_neither_sees_nor_calls_the_tool(self) -> None:
        listed = self.rpc("tools/list", mode=READONLY_MODE)
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertNotIn(DEPLOYMENT_TOOL_NAME, names)

        with self.temporary_roots():
            called = self.rpc(
                "tools/call",
                {"name": DEPLOYMENT_TOOL_NAME, "arguments": {"name": "alpha"}},
                mode=READONLY_MODE,
                request_id=2,
            )

        self.assertIn("error", called, called)
        self.assertIn("permission mode", called["error"]["message"])
        self.assertFalse((self.directory / DEPLOYMENT_DIRNAME).exists())

    def test_a_full_run_lists_the_tool_and_pauses_without_an_approval(self) -> None:
        listed = self.rpc("tools/list", mode=FULL_MODE)
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}
        self.assertIn(DEPLOYMENT_TOOL_NAME, tools)
        self.assertFalse(tools[DEPLOYMENT_TOOL_NAME]["annotations"]["readOnlyHint"])

        with self.temporary_roots():
            called = self.rpc(
                "tools/call",
                {"name": DEPLOYMENT_TOOL_NAME, "arguments": {"name": "alpha"}},
                mode=FULL_MODE,
                request_id=2,
            )

        self.assertNotIn("error", called, called)
        self.assertTrue(called["result"]["isError"])
        self.assertIn(
            "requires user approval",
            json.loads(called["result"]["content"][0]["text"])["error"],
        )
        self.assertFalse((self.directory / DEPLOYMENT_DIRNAME).exists())


class TestEndToEnd(DeploymentTestCase):
    """One complete deployment and one failed deployment, end to end."""

    async def test_a_complete_deployment_and_a_failed_rollback(self) -> None:
        directory = self.write_skill("alpha")
        self.declare(
            directory,
            {
                "version": 1,
                "dependencies": [
                    {"name": "demo", "version": ">=1.0", "source": SOURCE}
                ],
                "platform": {"os": ["linux"], "python": "3.11"},
            },
        )
        broken = self.write_skill("beta", entry=BROKEN_SCRIPT)
        self.declare(
            broken,
            {
                "version": 1,
                "dependencies": [{"name": "demo", "source": SOURCE}],
            },
        )
        config = self.config(sources=(SOURCE,))
        request = self.request(config=config)
        installed: list[InstallRequest] = []

        async def installer(install_request: InstallRequest) -> InstallOutcome:
            installed.append(install_request)
            (install_request.target / "demo").mkdir()
            (install_request.target / "demo" / "__init__.py").write_text(
                "", encoding="utf-8"
            )
            return InstallOutcome(True)

        with self.temporary_roots():
            with patch("myVision.genai.skill_deployment._pip_installer", installer):
                deployed = await _execute_tool_internal(
                    DEPLOYMENT_TOOL_NAME, {"name": "alpha"}, request, []
                )
                failed = await _execute_tool_internal(
                    DEPLOYMENT_TOOL_NAME, {"name": "beta"}, request, []
                )

            with patch(
                "myVision.api.chat_settings.default_roots", return_value=self.roots
            ):
                listed = get_chat_skills(request)

        self.assertTrue(deployed["success"])
        self.assertEqual(deployed["phase"], "register")
        self.assertEqual(deployed["start_command"], "./run")
        self.assertEqual(
            [event["phase"] for event in deployed["events"]],
            [
                "plan",
                "plan",
                "probe",
                "probe",
                "install",
                "install",
                "smoke",
                "smoke",
                "register",
                "register",
            ],
        )
        self.assertEqual(len(installed), 2)
        self.assertEqual(installed[0].dependencies[0].requirement, "demo>=1.0")
        self.assertEqual(installed[0].target, directory / DEPLOYMENT_DIRNAME / "site")
        self.assertTrue(
            (directory / DEPLOYMENT_DIRNAME / "site" / "demo" / "__init__.py").is_file()
        )

        self.assertFalse(failed["success"])
        self.assertEqual(failed["phase"], "smoke")
        self.assertIsNone(failed["start_command"])
        self.assertEqual(
            [event["phase"] for event in failed["events"][-2:]],
            ["rollback", "rollback"],
        )
        self.assertFalse((broken / DEPLOYMENT_DIRNAME).exists())
        self.assertEqual(
            sorted(path.name for path in broken.iterdir()),
            [SKILL_FILENAME, DECLARATION_FILENAME, "run"],
        )

        skills = {skill["name"]: skill for skill in listed["skills"]}
        self.assertEqual(
            skills["alpha"]["deployment"],
            {
                "phase": "register",
                "result": "success",
                "reason": deployed["reason"],
                "start_command": "./run",
                "deployed_files": True,
            },
        )
        self.assertEqual(
            skills["beta"]["deployment"],
            {
                "phase": "smoke",
                "result": "failure",
                "reason": failed["reason"],
                "start_command": None,
                "deployed_files": False,
            },
        )


class TestDeployedFiles(DeploymentTestCase):
    """Whether the status reports the deployed files a skill directory holds."""

    async def test_only_a_deployment_that_stays_reports_deployed_files(self) -> None:
        directory = self.write_skill("alpha")
        self.write_skill("beta", entry=BROKEN_SCRIPT)
        self.write_skill("gamma", root=self.builtin_root)

        self.assertFalse(deployment_status(self.skill("alpha"))["deployed_files"])

        deployed = await self.deploy("alpha")
        failed = await self.deploy("beta")

        self.assertTrue(deployed["success"])
        self.assertFalse(failed["success"])
        self.assertTrue(deployment_status(self.skill("alpha"))["deployed_files"])
        self.assertFalse(deployment_status(self.skill("beta"))["deployed_files"])
        self.assertFalse(deployment_status(self.skill("gamma"))["deployed_files"])

        # A redeploy that fails keeps the deployed files of the first one, so
        # the delete hint stays necessary while the latest attempt is shown.
        entry = directory / "run"
        entry.write_text(BROKEN_SCRIPT, encoding="utf-8")
        entry.chmod(0o755)
        again = await self.deploy("alpha")
        status = deployment_status(self.skill("alpha"))

        self.assertFalse(again["success"])
        self.assertEqual(status["result"], "failure")
        self.assertIsNone(status["start_command"])
        self.assertTrue(status["deployed_files"])
