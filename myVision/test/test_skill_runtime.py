"""Tests for the executable skill runtime.

Every test drives a stub process skill that the test writes into a temporary
directory. A stub never imports Frigate, answers only through the protocol and
is stopped by the runtime, which the cleanup of each test makes sure of.
"""

import asyncio
import json
import os
import re
import signal
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from myVision.genai.agent_skills import Skill, load_skill
from myVision.genai.skill_runtime import (
    RuntimeLimits,
    SkillInput,
    SkillRequestError,
    SkillRuntime,
    SkillState,
    SkillUnavailableError,
)

STUB_PRELUDE = r"""#!/usr/bin/env python3
# A stub process skill the runtime tests drive.

import json
import os
import subprocess
import sys
import time

PROTOCOL = "1.0"


def send(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def event(kind, **fields):
    payload = {"protocol": PROTOCOL, "type": kind}
    payload.update(fields)
    send(payload)


def ready(capabilities=("file_inputs",)):
    event("ready", capabilities=list(capabilities))


def result(identifier, output):
    event("result", id=identifier, output=output)


def error(identifier, message, retryable=None):
    fields = {"message": message}

    if identifier is not None:
        fields["id"] = identifier

    if retryable is not None:
        fields["retryable"] = retryable

    event("error", **fields)


def receive():
    line = sys.stdin.readline()

    if not line:
        raise SystemExit(0)

    return json.loads(line)


def print_out(text):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def log(text):
    sys.stderr.write(text + "\n")
    sys.stderr.flush()
"""

ECHO_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        result(incoming["id"], {
            "echo": incoming.get("input"),
            "capabilities": incoming.get("capabilities"),
            "parameters": incoming.get("parameters"),
            "inputs": incoming.get("inputs"),
            "keys": sorted(incoming),
            "env": dict(os.environ),
            "cwd": os.getcwd(),
        })
"""

PID_BODY = r"""
def main():
    grandchild = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"]
    )
    with open("pids.txt", "w") as handle:
        handle.write("%d %d\n" % (os.getpid(), grandchild.pid))
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        result(incoming["id"], {"ok": True})
"""

SLOW_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        with open("requests.log", "a") as handle:
            handle.write("request\n")
        time.sleep(0.5)
        result(incoming["id"], {"ok": True})
"""

RETRY_ONCE_BODY = r"""
ATTEMPTS = 0


def main():
    global ATTEMPTS
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        with open("requests.log", "a") as handle:
            handle.write("request\n")
        ATTEMPTS += 1
        if ATTEMPTS > 1:
            result(incoming["id"], {"ok": True})
            continue
        error(incoming["id"], "the input was not ready", retryable=True)
"""

ALWAYS_RETRYABLE_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        with open("requests.log", "a") as handle:
            handle.write("request\n")
        error(incoming["id"], "the input was not ready", retryable=True)
"""

FATAL_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        with open("requests.log", "a") as handle:
            handle.write("request\n")
        error(incoming["id"], "the input cannot be used", retryable=False)
"""

UNLABELLED_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        with open("requests.log", "a") as handle:
            handle.write("request\n")
        error(incoming["id"], "the input cannot be used")
"""

UNNAMED_ERROR_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        error(None, "the skill failed without naming a request")
"""

NOISY_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        print_out("processing the request")
        log("debug: working on it")
        print_out('{"looks": "like a result"}')
        print_out('["not", "an", "event"]')
        print_out("result: this is plain text")
        result(incoming["id"], {"ok": True})
"""

FLOOD_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        for index in range(2000):
            print_out("log line %d" % index)
        result(incoming["id"], {"ok": True})
"""

HUGE_LINE_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        print_out("x" * 400000)
        result(incoming["id"], {"ok": True})
"""

BIG_ENVELOPE_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        result(incoming["id"], {"text": "y" * 8000})
"""

SILENT_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
"""

NO_READY_BODY = r"""
def main():
    while True:
        receive()
"""

EXIT_BODY = r"""
def main():
    ready()
    raise SystemExit(3)
"""

EXIT_AFTER_RESULT_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        result(incoming["id"], {"ok": True})
        raise SystemExit(0)
"""

MISSING_ID_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        send({"protocol": PROTOCOL, "type": "result", "output": {"ok": True}})
"""

WRONG_TYPE_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        send({
            "protocol": PROTOCOL,
            "type": "result",
            "id": 7,
            "output": {"ok": True},
        })
"""

NO_OUTPUT_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        send({"protocol": PROTOCOL, "type": "result", "id": incoming["id"]})
"""

MISSING_VERSION_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        send({"type": "result", "id": incoming["id"], "output": {"ok": True}})
"""

WRONG_VERSION_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        send({
            "protocol": "1.1",
            "type": "result",
            "id": incoming["id"],
            "output": {"ok": True},
        })
"""

UNKNOWN_TYPE_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        send({"protocol": PROTOCOL, "type": "partial", "id": incoming["id"]})
"""

SECOND_READY_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        ready()
"""

BEFORE_READY_BODY = r"""
def main():
    send({"protocol": PROTOCOL, "type": "result", "id": "early", "output": 1})
    while True:
        receive()
"""

STATS_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        event("stats", duration_ms=12, frames=3)
        send({"type": "stats", "note": "no protocol version"})
        send({"type": "stats", "protocol": 5})
        result(incoming["id"], {"ok": True})
"""

MANY_STATS_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        for index in range(50):
            event("stats", index=index, note="a stats event of some length")
        result(incoming["id"], {"ok": True})
"""

CPU_BURN_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        with open("requests.log", "a") as handle:
            handle.write("request\n")
        while True:
            pass
"""

OWN_STATE_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        with open("scratch.txt", "w") as handle:
            handle.write("written by the skill")
        result(incoming["id"], {"ok": True})
"""

INPUT_REQUEST_BODY = r"""
PATHS = __PATHS__
USE_STAGED = __USE_STAGED__


def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        identifier = incoming["id"]
        paths = [entry["path"] for entry in incoming["inputs"]] if USE_STAGED else []
        paths = paths + list(PATHS)
        outcomes = []
        for path in paths:
            event("input_request", id=identifier, path=path)
            answer = receive()
            entry = {
                "path": path,
                "type": answer["type"],
                "reason": answer.get("reason", ""),
                "granted_path": answer.get("path", ""),
                "content": "",
            }
            if answer["type"] == "input_granted":
                try:
                    with open(answer["path"]) as handle:
                        entry["content"] = handle.read()
                except OSError:
                    entry["content"] = ""
            outcomes.append(entry)
        result(identifier, {"outcomes": outcomes, "inputs": incoming["inputs"]})
"""

IDLE_ERROR_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        result(incoming["id"], {"ok": True})
        error(None, "the skill failed while it was idle")
"""

IDLE_RESULT_BODY = r"""
def main():
    ready()
    while True:
        incoming = receive()
        if incoming["type"] == "shutdown":
            return
        result(incoming["id"], {"ok": True})
        send({"protocol": PROTOCOL, "type": "result", "id": incoming["id"], "output": 1})
"""


def _script(body: str, **values: object) -> str:
    """Return a stub entry point that runs the given body as its main loop."""
    script = f"{STUB_PRELUDE}\n{body}\n\nmain()\n"

    for key, value in values.items():
        script = script.replace(f"__{key.upper()}__", repr(value))

    return script


def _running(pid: int) -> bool:
    """Return whether a process is still running, ignoring a zombie."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            data = handle.read()
    except OSError:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

        return True

    state = data.rsplit(b")", 1)[-1].split()[0]
    return state not in (b"Z", b"X")


def _read_pids(path: Path) -> list[int]:
    """Return the process ids a stub wrote down, when it wrote any."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []

    return [int(part) for part in text.split() if part.isdigit()]


def _lines(path: Path) -> list[str]:
    """Return the lines a stub appended to a file, when it wrote any."""
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def _snapshot(directory: Path) -> dict[str, bytes]:
    """Return what a directory holds, keyed by the path below it."""
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


class RuntimeTestCase(unittest.IsolatedAsyncioTestCase):
    """A temporary skill root, a staging root and a runtime per test."""

    async def asyncSetUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="frigate-skill-runtime-")
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)
        self.skills_root = self.root / "chat_skills"
        self.skills_root.mkdir()
        self.staging = self.root / "staging"
        self.staging.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        (self.state / "cameras.json").write_text('{"front": {}}', encoding="utf-8")
        (self.state / "events.json").write_text("[]", encoding="utf-8")
        (self.state / "config.yml").write_text("cameras: {}\n", encoding="utf-8")
        self._runtime: SkillRuntime | None = None
        self.addCleanup(self._kill_leftovers)

    def _kill_leftovers(self) -> None:
        for path in self.skills_root.glob("*/pids.txt"):
            for pid in _read_pids(path):
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass

    def make_runtime(self, **overrides: float | int) -> SkillRuntime:
        """Return a runtime that keeps every process inside the test."""
        limits = replace(
            RuntimeLimits(
                startup_timeout=5.0,
                request_timeout=5.0,
                shutdown_grace=1.0,
                max_message_bytes=64 * 1024,
                max_log_bytes=4096,
                max_log_line_bytes=512,
                max_stats_bytes=1024,
            ),
            **overrides,
        )
        runtime = SkillRuntime(
            denied_roots=(self.skills_root,),
            staging_root=self.staging,
            limits=limits,
        )
        self._runtime = runtime
        self.addAsyncCleanup(runtime.stop)
        return runtime

    def write_skill(
        self,
        name: str,
        body: str,
        *,
        capabilities: tuple[str, ...] = ("file_inputs",),
        parameters: str = "",
        executable: bool = True,
        entry: str = "run",
        shebang: str = "#!/usr/bin/env python3",
        **values: object,
    ) -> Skill:
        """Write a skill directory with a stub entry point and load it."""
        directory = self.skills_root / name
        directory.mkdir(parents=True, exist_ok=True)
        lines = [
            "---",
            f"name: {name}",
            f"description: A stub skill named {name}.",
        ]

        if capabilities:
            lines.append("capabilities:")
            lines.extend(f"  - {capability}" for capability in capabilities)

        if parameters:
            lines.append(parameters)

        lines.append("---")
        (directory / "SKILL.md").write_text(
            "\n".join(lines) + "\n\nThe body of the stub skill.\n", encoding="utf-8"
        )

        if body:
            placeholders: dict[str, object] = {"paths": [], "use_staged": False}
            placeholders.update(values)
            entry_path = directory / entry
            entry_path.write_text(
                f"{shebang}\n{_script(body, **placeholders)}", encoding="utf-8"
            )
            entry_path.chmod(0o755 if executable else 0o644)

        return load_skill(directory, root=self.skills_root, source="user")

    async def wait_unavailable(self, name: str, timeout: float = 5.0) -> SkillState:
        """Return the state of a skill once it stopped serving."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        state = self._runtime.state(name) if self._runtime else None

        while loop.time() < deadline:
            state = self._runtime.state(name) if self._runtime else None

            if state is not None and not state.available:
                return state

            await asyncio.sleep(0.05)

        assert state is not None
        return state

    async def wait_gone(self, pids: list[int], timeout: float = 5.0) -> bool:
        """Return whether every process has ended before the timeout."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        while loop.time() < deadline:
            if not any(_running(pid) for pid in pids):
                return True

            await asyncio.sleep(0.05)

        return not any(_running(pid) for pid in pids)


class TestProcessLifecycle(RuntimeTestCase):
    """Task 4.1: one process per skill, isolated failures and no leftovers."""

    async def test_start_and_stop_leave_no_process(self) -> None:
        skill = self.write_skill("lifecycle", PID_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        state = runtime.state(skill.name)
        self.assertIsNotNone(state)
        assert state is not None
        self.assertTrue(state.available)
        self.assertIsNone(state.reason)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output, {"ok": True})

        pids = _read_pids(skill.directory / "pids.txt")
        self.assertEqual(len(pids), 2)
        self.assertTrue(all(_running(pid) for pid in pids))

        await runtime.stop()
        self.assertTrue(await self.wait_gone(pids))

    async def test_a_failing_skill_does_not_affect_another(self) -> None:
        broken = self.write_skill("broken", "", entry="missing")
        healthy = self.write_skill("healthy", ECHO_BODY)
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(broken)

        self.assertIn("run entry point", str(caught.exception))

        state = runtime.state(broken.name)
        assert state is not None
        self.assertFalse(state.available)
        self.assertIn("run entry point", state.reason or "")

        await runtime.start_skill(healthy)
        outcome = await runtime.request(healthy.name, payload={"n": 1})
        self.assertEqual(outcome.output["echo"], {"n": 1})

    async def test_an_entry_point_that_cannot_run_is_reported(self) -> None:
        skill = self.write_skill("not-executable", ECHO_BODY, executable=False)
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(skill)

        self.assertIn("not executable", str(caught.exception))

    async def test_an_entry_point_without_a_shebang_is_reported(self) -> None:
        skill = self.write_skill("no-shebang", ECHO_BODY, shebang="import json")
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(skill)

        self.assertIn("shebang", str(caught.exception))

    async def test_a_prompt_skill_is_not_started(self) -> None:
        skill = self.write_skill("prompt", ECHO_BODY, capabilities=())
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(skill)

        self.assertIn("not a process skill", str(caught.exception))

    async def test_an_abnormal_exit_marks_the_skill_unavailable(self) -> None:
        exiting = self.write_skill("exiting", EXIT_BODY)
        healthy = self.write_skill("healthy", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(exiting)
        await runtime.start_skill(healthy)

        state = await self.wait_unavailable(exiting.name)
        self.assertIn("ended unexpectedly", state.reason or "")

        with self.assertRaises(SkillUnavailableError):
            await runtime.request(exiting.name, payload={"n": 1})

        outcome = await runtime.request(healthy.name, payload={"n": 2})
        self.assertEqual(outcome.output["echo"], {"n": 2})

    async def test_stopping_the_runtime_stops_every_skill(self) -> None:
        first = self.write_skill("first", PID_BODY)
        second = self.write_skill("second", PID_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(first)
        await runtime.start_skill(second)

        pids = _read_pids(first.directory / "pids.txt") + _read_pids(
            second.directory / "pids.txt"
        )
        self.assertEqual(len(pids), 4)

        await runtime.stop()
        self.assertTrue(await self.wait_gone(pids))

        for name in (first.name, second.name):
            state = runtime.state(name)
            assert state is not None
            self.assertFalse(state.available)

    async def test_an_unknown_skill_is_reported(self) -> None:
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request("nothing", payload={})

        self.assertIn("not running", str(caught.exception))


class TestVersionedProtocol(RuntimeTestCase):
    """Task 4.2: versioned line events and readable protocol errors."""

    async def test_a_supported_version_is_accepted_and_kept(self) -> None:
        skill = self.write_skill("compatible", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        state = runtime.state(skill.name)
        assert state is not None
        self.assertEqual(state.protocol, "1.0")

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output["echo"], {"n": 1})

    async def test_a_newer_major_version_is_refused(self) -> None:
        skill = self.write_skill(
            "major",
            "PROTOCOL = '2.0'\n\n" + ECHO_BODY,
        )
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(skill)

        self.assertIn("2.0", str(caught.exception))
        self.assertIn("does not support", str(caught.exception))

    async def test_a_newer_minor_version_is_refused(self) -> None:
        skill = self.write_skill("minor", "PROTOCOL = '1.1'\n\n" + ECHO_BODY)
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(skill)

        self.assertIn("1.1", str(caught.exception))

    async def test_an_unreadable_version_is_refused(self) -> None:
        skill = self.write_skill("unreadable", "PROTOCOL = 'one'\n\n" + ECHO_BODY)
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(skill)

        self.assertIn("unreadable protocol version", str(caught.exception))

    async def test_a_result_without_an_id_is_a_protocol_error(self) -> None:
        skill = self.write_skill("no-id", MISSING_ID_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={})

        self.assertIn("protocol error", str(caught.exception))
        self.assertIn("no request id", str(caught.exception))

        state = runtime.state(skill.name)
        assert state is not None
        self.assertFalse(state.available)

    async def test_a_result_with_a_wrong_field_type_is_a_protocol_error(self) -> None:
        skill = self.write_skill("wrong-type", WRONG_TYPE_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={})

        self.assertIn("no request id", str(caught.exception))

    async def test_a_result_without_an_output_is_a_protocol_error(self) -> None:
        skill = self.write_skill("no-output", NO_OUTPUT_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={})

        self.assertIn("no output", str(caught.exception))

    async def test_a_message_without_a_version_is_a_protocol_error(self) -> None:
        skill = self.write_skill("no-version", MISSING_VERSION_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={})

        self.assertIn("no protocol version", str(caught.exception))

    async def test_a_message_of_another_version_is_a_protocol_error(self) -> None:
        skill = self.write_skill("wrong-version", WRONG_VERSION_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={})

        self.assertIn("instead of 1.0", str(caught.exception))

    async def test_an_unknown_event_type_is_a_protocol_error(self) -> None:
        skill = self.write_skill("unknown-type", UNKNOWN_TYPE_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={})

        self.assertIn("unknown event type", str(caught.exception))

    async def test_a_second_ready_event_is_a_protocol_error(self) -> None:
        skill = self.write_skill("second-ready", SECOND_READY_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={})

        self.assertIn("second ready event", str(caught.exception))

    async def test_an_event_before_the_ready_event_is_a_protocol_error(self) -> None:
        skill = self.write_skill("early", BEFORE_READY_BODY)
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(skill)

        self.assertIn("before its ready event", str(caught.exception))

    async def test_an_event_while_no_request_is_in_flight_is_refused(self) -> None:
        skill = self.write_skill("idle-result", IDLE_RESULT_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={})
        self.assertEqual(outcome.output, {"ok": True})

        state = await self.wait_unavailable(skill.name)
        self.assertIn("no request was in flight", state.reason or "")

    async def test_an_error_while_idle_stops_the_skill(self) -> None:
        skill = self.write_skill("idle-error", IDLE_ERROR_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={})
        self.assertEqual(outcome.output, {"ok": True})

        state = await self.wait_unavailable(skill.name)
        self.assertIn("while no request was in flight", state.reason or "")


class TestCapabilityNegotiation(RuntimeTestCase):
    """Task 4.3: only the intersection is enabled and recorded."""

    async def test_only_the_intersection_is_enabled_and_recorded(self) -> None:
        skill = self.write_skill(
            "intersection",
            "READY_CAPABILITIES = ['file_inputs', 'other']\n\n"
            + ECHO_BODY.replace("    ready()\n", "    ready(READY_CAPABILITIES)\n"),
            capabilities=("file_inputs", "unknown_capability"),
        )
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        state = runtime.state(skill.name)
        assert state is not None
        self.assertEqual(
            state.declared_capabilities, ("file_inputs", "unknown_capability")
        )
        self.assertEqual(state.ready_capabilities, ("file_inputs", "other"))
        self.assertEqual(state.capabilities, ("file_inputs",))

    async def test_an_undeclared_capability_is_refused_without_forwarding(self) -> None:
        skill = self.write_skill(
            "undeclared",
            SLOW_BODY,
            capabilities=("file_inputs",),
        )
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillRequestError) as caught:
            await runtime.request(
                skill.name, payload={}, capabilities=("other_capability",)
            )

        self.assertIn("other_capability", str(caught.exception))
        self.assertEqual(_lines(skill.directory / "requests.log"), [])

        state = runtime.state(skill.name)
        assert state is not None
        self.assertTrue(state.available)

    async def test_no_shared_capability_refuses_enablement(self) -> None:
        skill = self.write_skill(
            "no-shared",
            "READY_CAPABILITIES = ['other']\n\n"
            + ECHO_BODY.replace("    ready()\n", "    ready(READY_CAPABILITIES)\n"),
            capabilities=("unknown_capability",),
        )
        runtime = self.make_runtime()

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(skill)

        self.assertIn("no capability", str(caught.exception))

    async def test_input_files_need_the_file_input_capability(self) -> None:
        skill = self.write_skill("inputs", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        granted = self.root / "granted.txt"
        granted.write_text("hello", encoding="utf-8")

        with self.assertRaises(SkillRequestError) as caught:
            await runtime.request(
                skill.name,
                payload={},
                inputs=(SkillInput("clip", granted),),
                capabilities=(),
            )

        self.assertIn("file_inputs", str(caught.exception))


class TestSingleRequestInFlight(RuntimeTestCase):
    """Task 4.4: one request in flight, a new one is dropped."""

    async def test_an_idle_skill_accepts_a_request(self) -> None:
        skill = self.write_skill("idle", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output["echo"], {"n": 1})

    async def test_a_second_request_is_dropped_and_the_first_completes(self) -> None:
        skill = self.write_skill("busy", SLOW_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        first = asyncio.create_task(runtime.request(skill.name, payload={"n": 1}))

        for _ in range(200):
            state = runtime.state(skill.name)
            assert state is not None

            if state.busy:
                break

            await asyncio.sleep(0.01)

        with self.assertRaises(SkillRequestError) as caught:
            await runtime.request(skill.name, payload={"n": 2})

        self.assertIn("busy", str(caught.exception))
        self.assertIn("dropped", str(caught.exception))

        outcome = await first
        self.assertEqual(outcome.output, {"ok": True})
        self.assertEqual(len(_lines(skill.directory / "requests.log")), 1)

    async def test_concurrent_callers_never_reach_the_skill_together(self) -> None:
        skill = self.write_skill("concurrent", SLOW_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcomes = await asyncio.gather(
            *(runtime.request(skill.name, payload={"n": index}) for index in range(5)),
            return_exceptions=True,
        )

        succeeded = [
            outcome for outcome in outcomes if not isinstance(outcome, BaseException)
        ]
        dropped = [
            outcome for outcome in outcomes if isinstance(outcome, SkillRequestError)
        ]

        self.assertEqual(len(succeeded), 1)
        self.assertEqual(len(dropped), 4)
        self.assertEqual(len(_lines(skill.directory / "requests.log")), 1)


class TestStructuredErrors(RuntimeTestCase):
    """Task 4.5: retryable errors retry, fatal and unlabelled errors stop."""

    async def test_a_retryable_error_is_retried(self) -> None:
        skill = self.write_skill("retry", RETRY_ONCE_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})

        self.assertEqual(outcome.output, {"ok": True})
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(len(_lines(skill.directory / "requests.log")), 2)

        state = runtime.state(skill.name)
        assert state is not None
        self.assertTrue(state.available)

    async def test_the_retry_cap_returns_a_readable_error(self) -> None:
        skill = self.write_skill("always", ALWAYS_RETRYABLE_BODY)
        runtime = self.make_runtime(max_retries=1)
        await runtime.start_skill(skill)

        with self.assertRaises(SkillRequestError) as caught:
            await runtime.request(skill.name, payload={"n": 1})

        self.assertIn("2 attempts", str(caught.exception))
        self.assertIn("the input was not ready", str(caught.exception))
        self.assertEqual(len(_lines(skill.directory / "requests.log")), 2)

        state = runtime.state(skill.name)
        assert state is not None
        self.assertTrue(state.available)

    async def test_a_fatal_error_stops_the_skill_without_a_retry(self) -> None:
        skill = self.write_skill("fatal", FATAL_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={"n": 1})

        self.assertIn("fatal error", str(caught.exception))
        self.assertIn("the input cannot be used", str(caught.exception))
        self.assertEqual(len(_lines(skill.directory / "requests.log")), 1)

        state = runtime.state(skill.name)
        assert state is not None
        self.assertFalse(state.available)

    async def test_an_unlabelled_error_is_treated_as_fatal(self) -> None:
        skill = self.write_skill("unlabelled", UNLABELLED_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={"n": 1})

        self.assertIn("fatal error", str(caught.exception))
        self.assertEqual(len(_lines(skill.directory / "requests.log")), 1)

    async def test_an_error_without_a_request_id_is_fatal(self) -> None:
        skill = self.write_skill("unnamed", UNNAMED_ERROR_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={"n": 1})

        self.assertIn("fatal error", str(caught.exception))

    async def test_a_retryable_error_with_another_id_is_a_protocol_error(self) -> None:
        skill = self.write_skill(
            "other-id",
            "def main():\n"
            "    ready()\n"
            "    while True:\n"
            "        incoming = receive()\n"
            "        if incoming['type'] == 'shutdown':\n"
            "            return\n"
            "        error('another-request', 'not mine', retryable=True)\n",
        )
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={})

        self.assertIn("protocol error", str(caught.exception))


class TestLogSeparation(RuntimeTestCase):
    """Task 4.6: log output never interrupts or replaces the protocol."""

    async def test_log_output_does_not_interrupt_the_protocol(self) -> None:
        skill = self.write_skill("noisy", NOISY_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output, {"ok": True})

        state = runtime.state(skill.name)
        assert state is not None
        self.assertIn("processing the request", state.log_lines)
        self.assertIn("debug: working on it", state.log_lines)
        self.assertIn('{"looks": "like a result"}', state.log_lines)
        self.assertIn('["not", "an", "event"]', state.log_lines)
        self.assertIn("result: this is plain text", state.log_lines)

    async def test_text_that_looks_like_a_result_is_not_a_result(self) -> None:
        skill = self.write_skill("noisy", NOISY_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertNotEqual(outcome.output, {"looks": "like a result"})

    async def test_a_log_flood_is_capped_and_the_protocol_survives(self) -> None:
        skill = self.write_skill("flood", FLOOD_BODY)
        runtime = self.make_runtime(max_log_bytes=2048)
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output, {"ok": True})

        state = runtime.state(skill.name)
        assert state is not None
        self.assertGreater(state.log_dropped_bytes, 0)
        self.assertLessEqual(state.log_bytes, 2048)

    async def test_a_line_too_long_to_read_is_log_output(self) -> None:
        skill = self.write_skill("huge-line", HUGE_LINE_BODY)
        runtime = self.make_runtime(max_message_bytes=4096)
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output, {"ok": True})

        state = runtime.state(skill.name)
        assert state is not None
        self.assertGreater(state.log_dropped_bytes, 0)

    async def test_an_oversized_envelope_is_a_protocol_error(self) -> None:
        skill = self.write_skill("big-envelope", BIG_ENVELOPE_BODY)
        runtime = self.make_runtime(max_message_bytes=4096)
        await runtime.start_skill(skill)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(skill.name, payload={"n": 1})

        self.assertIn("larger than the message size limit", str(caught.exception))


class TestLimitsAndTimeouts(RuntimeTestCase):
    """Task 4.7: startup timeout, request timeout and resource limits."""

    async def test_a_startup_timeout_fails_the_skill_only(self) -> None:
        silent = self.write_skill("silent", NO_READY_BODY)
        healthy = self.write_skill("healthy", ECHO_BODY)
        runtime = self.make_runtime(startup_timeout=0.4)
        await runtime.start_skill(healthy)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.start_skill(silent)

        self.assertIn("did not become ready", str(caught.exception))

        state = runtime.state(silent.name)
        assert state is not None
        self.assertFalse(state.available)

        outcome = await runtime.request(healthy.name, payload={"n": 1})
        self.assertEqual(outcome.output["echo"], {"n": 1})

    async def test_a_request_timeout_stops_the_process(self) -> None:
        silent = self.write_skill("silent", SILENT_BODY)
        healthy = self.write_skill("healthy", ECHO_BODY)
        runtime = self.make_runtime(request_timeout=0.4)
        await runtime.start_skill(silent)
        await runtime.start_skill(healthy)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(silent.name, payload={"n": 1})

        self.assertIn("did not answer", str(caught.exception))

        state = runtime.state(silent.name)
        assert state is not None
        self.assertFalse(state.available)

        with self.assertRaises(SkillUnavailableError):
            await runtime.request(silent.name, payload={"n": 2})

        outcome = await runtime.request(healthy.name, payload={"n": 3})
        self.assertEqual(outcome.output["echo"], {"n": 3})

    async def test_a_resource_limit_stops_the_process(self) -> None:
        burner = self.write_skill("burner", CPU_BURN_BODY)
        healthy = self.write_skill("healthy", ECHO_BODY)
        runtime = self.make_runtime(cpu_seconds=1, request_timeout=10.0)
        await runtime.start_skill(burner)
        await runtime.start_skill(healthy)

        with self.assertRaises(SkillUnavailableError) as caught:
            await runtime.request(burner.name, payload={"n": 1})

        self.assertIn("CPU time limit", str(caught.exception))

        state = runtime.state(burner.name)
        assert state is not None
        self.assertFalse(state.available)

        outcome = await runtime.request(healthy.name, payload={"n": 2})
        self.assertEqual(outcome.output["echo"], {"n": 2})


class TestContainment(RuntimeTestCase):
    """Task 4.8: the skill directory and the granted inputs only."""

    def _write_outside_file(self) -> Path:
        outside = self.root / "outside.txt"
        outside.write_text("outside the skill directory", encoding="utf-8")
        return outside

    async def test_paths_of_the_skill_directory_are_granted(self) -> None:
        skill = self.write_skill(
            "own-directory",
            INPUT_REQUEST_BODY,
            paths=["SKILL.md", str(self.skills_root / "own-directory" / "SKILL.md")],
        )
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={})
        outcomes = outcome.output["outcomes"]

        self.assertEqual([entry["type"] for entry in outcomes], ["input_granted"] * 2)
        self.assertTrue(outcomes[0]["granted_path"].endswith("SKILL.md"))

    async def test_paths_outside_the_skill_directory_are_denied(self) -> None:
        outside = self._write_outside_file()
        skill = self.write_skill(
            "outside",
            INPUT_REQUEST_BODY,
            paths=[
                "../outside.txt",
                str(outside),
                "subdir/../../outside.txt",
            ],
        )
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={})
        outcomes = outcome.output["outcomes"]

        self.assertEqual([entry["type"] for entry in outcomes], ["input_denied"] * 3)
        for entry in outcomes:
            self.assertTrue(entry["reason"])

    async def test_a_symlink_out_of_the_skill_directory_is_denied(self) -> None:
        outside = self._write_outside_file()
        skill = self.write_skill(
            "symlink",
            INPUT_REQUEST_BODY,
            paths=["escape.txt"],
        )
        (skill.directory / "escape.txt").symlink_to(outside)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={})
        outcomes = outcome.output["outcomes"]

        self.assertEqual(outcomes[0]["type"], "input_denied")
        self.assertTrue(outcomes[0]["reason"])

    async def test_a_granted_input_is_reachable_and_does_not_spread(self) -> None:
        outside = self._write_outside_file()
        granted = self.root / "granted.txt"
        granted.write_text("granted input", encoding="utf-8")
        skill = self.write_skill(
            "granted",
            INPUT_REQUEST_BODY,
            paths=[str(outside), str(self.staging)],
            use_staged=True,
        )
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(
            skill.name,
            payload={},
            inputs=(SkillInput("clip", granted),),
            capabilities=("file_inputs",),
        )
        outcomes = outcome.output["outcomes"]
        staged = outcome.output["inputs"][0]["path"]

        self.assertEqual(len(outcomes), 3)
        self.assertEqual(outcomes[0]["path"], staged)
        self.assertEqual(outcomes[0]["type"], "input_granted")
        self.assertEqual(outcomes[0]["content"], "granted input")
        self.assertEqual(outcomes[1]["type"], "input_denied")
        self.assertEqual(outcomes[2]["type"], "input_denied")
        self.assertTrue(outcomes[1]["reason"])
        self.assertTrue(outcomes[2]["reason"])

        # The staged copy belongs to that one request only.
        self.assertFalse(Path(staged).exists())
        self.assertTrue(granted.is_file())
        self.assertEqual(granted.read_text(encoding="utf-8"), "granted input")

    async def test_a_granted_input_is_a_copy_of_the_source(self) -> None:
        granted = self.root / "granted.txt"
        granted.write_text("granted input", encoding="utf-8")
        skill = self.write_skill("copy", INPUT_REQUEST_BODY, use_staged=True)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(
            skill.name,
            payload={},
            inputs=(SkillInput("clip", granted),),
            capabilities=("file_inputs",),
        )
        staged = outcome.output["inputs"][0]["path"]

        self.assertNotEqual(Path(staged).resolve(), granted.resolve())
        self.assertTrue(Path(staged).name.startswith("input-0"))
        self.assertEqual(Path(staged).parent.parent.resolve(), self.staging.resolve())

    async def test_an_input_inside_a_denied_root_is_refused(self) -> None:
        secret = self.skills_root / "secret.txt"
        secret.write_text("inside the skills root", encoding="utf-8")
        skill = self.write_skill("denied-input", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillRequestError) as caught:
            await runtime.request(
                skill.name,
                payload={},
                inputs=(SkillInput("secret", secret),),
                capabilities=("file_inputs",),
            )

        self.assertIn("never grants", str(caught.exception))

    async def test_an_input_that_resolves_into_a_denied_root_is_refused(self) -> None:
        secret = self.skills_root / "secret.txt"
        secret.write_text("inside the skills root", encoding="utf-8")
        link = self.root / "link.txt"
        link.symlink_to(secret)
        skill = self.write_skill("linked-input", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillRequestError) as caught:
            await runtime.request(
                skill.name,
                payload={},
                inputs=(SkillInput("secret", link),),
                capabilities=("file_inputs",),
            )

        self.assertIn("never grants", str(caught.exception))

    async def test_a_missing_input_is_refused(self) -> None:
        skill = self.write_skill("missing-input", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillRequestError) as caught:
            await runtime.request(
                skill.name,
                payload={},
                inputs=(SkillInput("clip", self.root / "nothing.txt"),),
                capabilities=("file_inputs",),
            )

        self.assertIn("is not a file", str(caught.exception))


class TestHarnessBoundary(RuntimeTestCase):
    """Task 4.9: no token, no credentials, no state change."""

    async def test_the_process_gets_no_token_and_no_credentials(self) -> None:
        skill = self.write_skill("environment", ECHO_BODY)
        runtime = self.make_runtime()

        with patch.dict(
            os.environ,
            {
                "FRIGATE_RUN_TOKEN": "run-token-value",
                "CAMERA_PASSWORD": "camera-password-value",
                "FRIGATE_JWT_SECRET": "jwt-secret-value",
            },
        ):
            await runtime.start_skill(skill)
            outcome = await runtime.request(skill.name, payload={"n": 1})

        environment = outcome.output["env"]
        self.assertLessEqual(set(environment), {"PATH", "LANG", "LC_ALL", "TZ"})
        self.assertNotIn("run-token-value", json.dumps(environment))
        self.assertNotIn("camera-password-value", json.dumps(environment))
        self.assertNotIn("jwt-secret-value", json.dumps(environment))

    async def test_the_process_runs_in_its_own_directory(self) -> None:
        skill = self.write_skill("cwd", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(
            Path(outcome.output["cwd"]).resolve(), skill.directory.resolve()
        )

    async def test_the_request_carries_nothing_but_the_contract(self) -> None:
        skill = self.write_skill("shape", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(
            skill.name, payload={"n": 1}, capabilities=("file_inputs",)
        )

        self.assertEqual(
            outcome.output["keys"],
            [
                "capabilities",
                "id",
                "input",
                "inputs",
                "parameters",
                "protocol",
                "type",
            ],
        )
        self.assertEqual(outcome.output["inputs"], [])
        self.assertEqual(outcome.output["capabilities"], ["file_inputs"])

    async def test_a_request_does_not_change_frigate_state(self) -> None:
        skill = self.write_skill("own-state", OWN_STATE_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        before = _snapshot(self.state)
        outcome = await runtime.request(skill.name, payload={"n": 1})
        after = _snapshot(self.state)

        self.assertEqual(outcome.output, {"ok": True})
        self.assertEqual(before, after)
        self.assertTrue((skill.directory / "scratch.txt").is_file())
        self.assertEqual(
            _snapshot(self.skills_root),
            {
                "own-state/SKILL.md": (skill.directory / "SKILL.md").read_bytes(),
                "own-state/run": (skill.directory / "run").read_bytes(),
                "own-state/scratch.txt": b"written by the skill",
            },
        )

    async def test_saved_parameter_values_are_delivered(self) -> None:
        skill = self.write_skill(
            "parameters",
            ECHO_BODY,
            parameters=(
                "parameters:\n"
                "  - name: threshold\n"
                "    type: number\n"
                "    required: false\n"
                "    default: 0.5\n"
            ),
        )
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(
            skill.name, payload={}, parameters={"threshold": 0.25}
        )
        self.assertEqual(outcome.output["parameters"], {"threshold": 0.25})

        default = await runtime.request(skill.name, payload={})
        self.assertEqual(default.output["parameters"], {"threshold": 0.5})

    async def test_a_saved_value_that_breaks_its_declaration_is_refused(self) -> None:
        skill = self.write_skill(
            "bad-parameters",
            SLOW_BODY,
            parameters=(
                "parameters:\n"
                "  - name: threshold\n"
                "    type: number\n"
                "    required: true\n"
            ),
        )
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        with self.assertRaises(SkillRequestError) as caught:
            await runtime.request(
                skill.name, payload={}, parameters={"threshold": "not a number"}
            )

        self.assertIn("threshold", str(caught.exception))
        self.assertNotIn("not a number", str(caught.exception))
        self.assertEqual(_lines(skill.directory / "requests.log"), [])


class TestDiagnostics(RuntimeTestCase):
    """Task 4.10: stats and log summaries are diagnostics only."""

    async def test_a_request_without_stats_still_returns_a_result(self) -> None:
        skill = self.write_skill("no-stats", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})

        self.assertEqual(outcome.output["echo"], {"n": 1})
        state = runtime.state(skill.name)
        assert state is not None
        self.assertEqual(state.stats, ())

    async def test_malformed_stats_never_fail_a_request(self) -> None:
        skill = self.write_skill("stats", STATS_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output, {"ok": True})

        state = runtime.state(skill.name)
        assert state is not None
        self.assertEqual(len(state.stats), 3)
        self.assertTrue(state.available)

    async def test_the_stats_ring_stays_bounded(self) -> None:
        skill = self.write_skill("many-stats", MANY_STATS_BODY)
        runtime = self.make_runtime(max_stats_bytes=512)
        await runtime.start_skill(skill)

        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output, {"ok": True})

        state = runtime.state(skill.name)
        assert state is not None
        self.assertLess(len(state.stats), 50)
        self.assertTrue(state.available)


class TestRuntimeState(RuntimeTestCase):
    """The state the registry information of a process skill is built from."""

    async def test_the_state_reports_the_negotiated_protocol(self) -> None:
        skill = self.write_skill("state", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        state = runtime.state(skill.name)
        assert state is not None

        self.assertEqual(state.name, "state")
        self.assertTrue(state.available)
        self.assertIsNone(state.reason)
        self.assertEqual(state.protocol, "1.0")
        self.assertEqual(state.declared_capabilities, ("file_inputs",))
        self.assertEqual(state.ready_capabilities, ("file_inputs",))
        self.assertEqual(state.capabilities, ("file_inputs",))
        self.assertFalse(state.busy)

        self.assertEqual(set(runtime.states()), {"state"})

    async def test_a_failed_start_keeps_the_skill_unavailable(self) -> None:
        skill = self.write_skill("no-ready", NO_READY_BODY)
        runtime = self.make_runtime(startup_timeout=0.3)

        with self.assertRaises(SkillUnavailableError):
            await runtime.start_skill(skill)

        state = runtime.state(skill.name)
        assert state is not None
        self.assertFalse(state.available)
        self.assertIn("did not become ready", state.reason or "")

    async def test_a_stopped_skill_can_be_started_again(self) -> None:
        skill = self.write_skill("restart", ECHO_BODY)
        runtime = self.make_runtime()
        await runtime.start_skill(skill)
        await runtime.stop_skill(skill.name)

        state = runtime.state(skill.name)
        assert state is not None
        self.assertFalse(state.available)

        await runtime.start_skill(skill)
        outcome = await runtime.request(skill.name, payload={"n": 1})
        self.assertEqual(outcome.output["echo"], {"n": 1})


DOCS = (
    Path(__file__).resolve().parents[2]
    / "docs/docs/configuration/genai/executable_skills.md"
)

MANIFEST_FENCE = re.compile(
    r'```md title="chat_skills/(?P<name>[^/"]+)/SKILL\.md"\n(?P<body>.*?)```',
    re.DOTALL,
)

ENTRY_FENCE = re.compile(
    r'```python title="chat_skills/(?P<name>[^/"]+)/run"\n(?P<body>.*?)```',
    re.DOTALL,
)


class TestDocumentedExample(RuntimeTestCase):
    """Task 4.11: the documented example is a skill that validates and runs."""

    def example(self) -> tuple[str, str, str]:
        """Return the name, the manifest and the entry point of the example."""
        text = DOCS.read_text(encoding="utf-8")
        manifests = {
            match["name"]: match["body"] for match in MANIFEST_FENCE.finditer(text)
        }
        entries = {match["name"]: match["body"] for match in ENTRY_FENCE.finditer(text)}

        self.assertGreaterEqual(len(manifests), 1)
        self.assertEqual(set(manifests), set(entries))

        name = next(iter(manifests))
        return name, manifests[name], entries[name]

    def write_example(self) -> Skill:
        """Write the documented example into the skill root and load it."""
        name, manifest, entry = self.example()
        directory = self.skills_root / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "SKILL.md").write_text(manifest, encoding="utf-8")
        entry_path = directory / "run"
        entry_path.write_text(entry, encoding="utf-8")
        entry_path.chmod(0o755)

        return load_skill(directory, root=self.skills_root, source="user")

    async def test_the_documented_manifest_is_a_valid_process_skill(self) -> None:
        skill = self.write_example()

        self.assertEqual(skill.kind, "process")
        self.assertEqual(skill.capabilities, ("file_inputs",))
        self.assertEqual(skill.version, "1.0.0")
        self.assertEqual(
            [parameter.name for parameter in skill.parameters], ["max_lines"]
        )

    async def test_the_documented_skill_answers_a_request(self) -> None:
        skill = self.write_example()
        runtime = self.make_runtime()
        await runtime.start_skill(skill)

        granted = self.root / "sidecar.txt"
        granted.write_text(
            "first line\nsecond line\nthird line\nfourth line\nfifth line\nsixth line\n",
            encoding="utf-8",
        )

        outcome = await runtime.request(
            skill.name,
            payload={"question": "what does it hold"},
            inputs=(SkillInput("sidecar", granted),),
            capabilities=("file_inputs",),
            parameters={"max_lines": 2},
        )

        self.assertEqual(
            outcome.output,
            {
                "files": [
                    {
                        "name": "sidecar",
                        "lines": 6,
                        "head": ["first line", "second line"],
                    }
                ]
            },
        )

        default = await runtime.request(
            skill.name,
            payload={},
            inputs=(SkillInput("sidecar", granted),),
            capabilities=("file_inputs",),
        )

        self.assertEqual(len(default.output["files"][0]["head"]), 5)
        self.assertEqual(default.output["files"][0]["lines"], 6)


if __name__ == "__main__":
    unittest.main()
