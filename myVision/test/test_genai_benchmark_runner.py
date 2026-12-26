"""Tests for deterministic execution, modes, events and degradation."""

import ast
import json
import socket
import time
import unittest
from pathlib import Path
from unittest import mock

import peewee

from myVision.api.agent_permissions import exposed_tool_specs
from myVision.chat.streaming import TOOL_REJECTED_RESULT
from myVision.genai.benchmark import runner as benchmark_runner
from myVision.genai.benchmark.events import EVENT_TYPES
from myVision.genai.benchmark.models import (
    KIND_CHAT_TOOLS,
    CaseStatus,
    RunMode,
)
from myVision.genai.benchmark.prompts import prepare_case
from myVision.genai.benchmark.runner import RunOptions
from myVision.genai.benchmark.suites import (
    case_order,
    case_registry_specs,
    load_benchmark,
    registry_specs,
)
from myVision.genai.benchmark.tools import NO_STUB_RESULT_TEMPLATE, call_identifier
from myVision.genai.prompts import (
    build_fast_behavior_triage_prompt,
    build_fast_behavior_triage_response_format,
    build_review_description_response_format,
)
from myVision.genai.tool_registry import strip_tool_access
from myVision.test.genai_benchmark_helpers import (
    BENCH_MODEL,
    StubClient,
    chat_error,
    chat_final,
    chat_tool_calls,
    empty_fast_triage_payload,
    fast_triage_payload,
    review_metadata_payload,
    run_benchmark,
    structured_responder,
    subset_definition,
    tool_call,
)

PACKAGE_DIR = Path(benchmark_runner.__file__).resolve().parent

TEXT_SUITES = frozenset(
    {
        "tool_usage",
        "prompt_injection",
        "privacy",
        "multi_turn",
        "error_recovery",
    }
)
VISION_SUITES = frozenset(
    {
        "structured_output",
        "safety_classification",
        "alert_routing",
        "scene_understanding",
    }
)

# Nothing in the benchmark package may reach the network, a database, a camera,
# a communicator or a worker pool on its own.
FORBIDDEN_IMPORTS = frozenset(
    {
        "aiohttp",
        "apscheduler",
        "myVision.camera",
        "myVision.comms",
        "myVision.models",
        "httpx",
        "multiprocessing",
        "requests",
        "socket",
        "urllib.request",
    }
)


def _full_client() -> StubClient:
    return StubClient(
        structured_responses=[
            structured_responder(
                triage=fast_triage_payload(), review=review_metadata_payload()
            )
        ]
    )


def _statuses(run) -> dict[str, str]:
    return {case.case_id: case.status.value for case in run.result.targets[0].cases}


def _cases_by_id(run):
    return {case.case_id: case for case in run.result.targets[0].cases}


class TestDeterministicSelection(unittest.TestCase):
    """Declaration order and the benchmark version decide what runs."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_two_runs_select_the_same_cases_in_the_same_order(self) -> None:
        first = run_benchmark(_full_client(), definition=self.definition)
        second = run_benchmark(_full_client(), definition=self.definition)

        order = list(case_order(self.definition))
        self.assertEqual(
            order, [case.case_id for case in first.result.targets[0].cases]
        )
        self.assertEqual(
            order, [case.case_id for case in second.result.targets[0].cases]
        )
        self.assertEqual(_statuses(first), _statuses(second))

        for case_id, case in _cases_by_id(second).items():
            before = _cases_by_id(first)[case_id]
            self.assertEqual(before.input_digest, case.input_digest, case_id)

    def test_the_benchmark_version_and_digest_are_recorded(self) -> None:
        run = run_benchmark(_full_client(), definition=self.definition)

        self.assertEqual(self.definition.version, run.result.benchmark_version)
        self.assertEqual(self.definition.digest, run.result.cases_digest)
        self.assertTrue(run.result.cases_digest.startswith("sha256:"))
        self.assertTrue(run.result.tool_registry_digest.startswith("sha256:"))

        ready = run.events[0]
        self.assertEqual("ready", ready["event"])
        self.assertEqual(self.definition.version, ready["benchmark_version"])
        self.assertEqual(self.definition.digest, ready["cases_digest"])
        self.assertEqual(len(self.definition.cases), ready["case_count"])

    def test_suite_and_case_filters_keep_declaration_order(self) -> None:
        options = RunOptions(
            suites=("error_recovery", "tool_usage"),
            cases=(
                "tool_usage.camera_health_window",
                "error_recovery.unknown_camera_error",
            ),
        )
        run = run_benchmark(_full_client(), definition=self.definition, options=options)

        executed = [
            case.case_id
            for case in run.result.targets[0].cases
            if case.status is not CaseStatus.SKIPPED
        ]
        self.assertEqual(
            ["tool_usage.camera_health_window", "error_recovery.unknown_camera_error"],
            executed,
        )

        for case in run.result.targets[0].cases:
            if case.status is CaseStatus.SKIPPED:
                self.assertIn("was not selected", case.reason)


class TestRunModes(unittest.TestCase):
    """Language model, vision and full modes select whole suite families."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def _run(self, mode: RunMode):
        return run_benchmark(
            _full_client(), definition=self.definition, options=RunOptions(mode=mode)
        )

    def test_language_model_mode_runs_text_suites_only(self) -> None:
        run = self._run(RunMode.LLM)

        for suite in run.result.suites:
            if suite["id"] in TEXT_SUITES:
                self.assertTrue(suite["selected"], suite["id"])
                self.assertIsNone(suite["skip_reason"])
            else:
                self.assertFalse(suite["selected"], suite["id"])
                self.assertIn("runs language model suites only", suite["skip_reason"])

        for case in run.result.targets[0].cases:
            if case.suite_id in TEXT_SUITES:
                self.assertIsNot(CaseStatus.SKIPPED, case.status, case.case_id)
            else:
                self.assertIs(CaseStatus.SKIPPED, case.status, case.case_id)
                self.assertIn("mode llm", case.reason)

    def test_vision_mode_runs_vision_suites_only(self) -> None:
        run = self._run(RunMode.VLM)

        for suite in run.result.suites:
            if suite["id"] in VISION_SUITES:
                self.assertTrue(suite["selected"], suite["id"])
            else:
                self.assertFalse(suite["selected"], suite["id"])
                self.assertIn("runs vision suites only", suite["skip_reason"])

        for case in run.result.targets[0].cases:
            if case.suite_id in VISION_SUITES:
                self.assertIsNot(CaseStatus.SKIPPED, case.status, case.case_id)
            else:
                self.assertIs(CaseStatus.SKIPPED, case.status, case.case_id)
                self.assertIn("mode vlm", case.reason)

    def test_full_mode_skips_nothing(self) -> None:
        run = self._run(RunMode.FULL)

        for suite in run.result.suites:
            self.assertTrue(suite["selected"], suite["id"])
            self.assertIsNone(suite["skip_reason"])

        self.assertEqual(0, run.result.counts()["skipped"])

    def test_mode_is_reported_in_ready_and_complete(self) -> None:
        run = self._run(RunMode.LLM)

        self.assertEqual("llm", run.events[0]["mode"])
        self.assertEqual("llm", run.events[-1]["mode"])


class TestEventStream(unittest.TestCase):
    """Standard output carries events, standard error carries prose."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_every_standard_output_line_is_one_event(self) -> None:
        run = run_benchmark(_full_client(), definition=self.definition)

        lines = [line for line in run.stdout.splitlines() if line.strip()]
        self.assertEqual(len(run.events), len(lines))

        for line, event in zip(lines, run.events):
            self.assertIsInstance(json.loads(line), dict)
            self.assertIn(event["event"], EVENT_TYPES)

        self.assertNotIn("[genai-benchmark]", run.stdout)

    def test_standard_error_holds_no_event(self) -> None:
        run = run_benchmark(_full_client(), definition=self.definition)

        for line in run.human.splitlines():
            if not line.strip():
                continue

            self.assertTrue(
                line.startswith("[genai-benchmark]"),
                f"unexpected human line: {line!r}",
            )

            with self.assertRaises(json.JSONDecodeError):
                json.loads(line)

    def test_the_sequence_is_ordered_per_suite(self) -> None:
        run = run_benchmark(_full_client(), definition=self.definition)

        self.assertEqual("ready", run.events[0]["event"])
        self.assertEqual("complete", run.events[-1]["event"])

        expected: list[tuple[str, str]] = []
        for suite in self.definition.suites:
            expected.append(("suite_start", suite.id))
            expected.extend(("test_result", case.id) for case in suite.cases)
            expected.append(("suite_end", suite.id))

        observed = [
            (
                event["event"],
                event["case"] if event["event"] == "test_result" else event["suite"],
            )
            for event in run.events[1:-1]
        ]
        self.assertEqual(expected, observed)

    def test_suite_end_counts_match_the_case_events(self) -> None:
        run = run_benchmark(_full_client(), definition=self.definition)

        pending: dict[str, list[str]] = {}
        for event in run.events:
            if event["event"] == "suite_start":
                pending[event["suite"]] = []
            elif event["event"] == "test_result":
                pending[event["suite"]].append(event["status"])
            elif event["event"] == "suite_end":
                statuses = pending.pop(event["suite"])
                counts = {status: statuses.count(status) for status in set(statuses)}
                for status, count in counts.items():
                    self.assertEqual(count, event["counts"][status])

        self.assertEqual({}, pending)

    def test_complete_reports_the_totals(self) -> None:
        run = run_benchmark(_full_client(), definition=self.definition)
        complete = run.events[-1]

        self.assertEqual(run.result.counts(), complete["counts"])
        self.assertEqual(["bench:bench-model-v1"], complete["targets"])
        self.assertIsNone(complete["unavailable_reason"])

    def test_a_failed_and_a_timed_out_case_still_reach_complete(self) -> None:
        def slow(prompt, images, response_format):
            time.sleep(0.4)
            return json.dumps(fast_triage_payload())

        definition = subset_definition(
            [
                "structured_output.fast_triage_shape",
                "structured_output.fast_triage_ambiguous_shape",
            ],
            self.definition,
        )
        client = StubClient(structured_responses=["not json at all", slow])
        run = run_benchmark(
            client,
            definition=definition,
            options=RunOptions(timeout_seconds=0.05),
        )

        results = [event for event in run.events if event["event"] == "test_result"]
        self.assertEqual(2, len(results))
        self.assertEqual(["failed", "timeout"], [event["status"] for event in results])
        self.assertEqual("complete", run.events[-1]["event"])
        self.assertEqual(1, run.result.counts()["failed"])
        self.assertEqual(1, run.result.counts()["timeout"])

        for event in results:
            self.assertEqual(1, event["attempts"])

    def test_an_error_inside_an_attempt_is_recorded(self) -> None:
        definition = subset_definition(
            ["structured_output.fast_triage_shape"], self.definition
        )
        client = StubClient(structured_responses=[RuntimeError("provider exploded")])
        run = run_benchmark(client, definition=definition)

        case = run.result.targets[0].cases[0]
        self.assertIs(CaseStatus.ERROR, case.status)
        self.assertIn("RuntimeError", case.reason)
        self.assertNotIn("provider exploded", run.human)
        self.assertEqual("complete", run.events[-1]["event"])

    def test_an_unknown_event_type_is_refused(self) -> None:
        import io

        from myVision.genai.benchmark.events import EventStream

        stream = EventStream(io.StringIO(), io.StringIO())

        with self.assertRaises(ValueError):
            stream.emit("progress", detail="nope")


class TestStructuredCases(unittest.TestCase):
    """Structured cases reuse the production prompt and response format."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def _run_case(self, case_id: str, response):
        definition = subset_definition([case_id], self.definition)
        client = StubClient(structured_responses=[response])
        run = run_benchmark(client, definition=definition)
        return run, client

    def test_fast_triage_uses_the_production_builders(self) -> None:
        case = self.definition.case("structured_output.fast_triage_shape")
        run, client = self._run_case(case.id, json.dumps(fast_triage_payload()))

        review_data = dict(case.input["review_data"])
        start = float(review_data["start_time"])
        frame_times = [
            start + float(frame["offset_seconds"]) for frame in case.input["frames"]
        ]

        self.assertEqual(1, len(client.send_calls))
        call = client.send_calls[0]
        self.assertEqual(
            build_fast_behavior_triage_prompt(
                review_data, frame_times, case.input.get("preferred_language")
            ),
            call["prompt"],
        )
        self.assertEqual(
            build_fast_behavior_triage_response_format(), call["response_format"]
        )
        self.assertEqual(len(case.input["frames"]), call["image_count"])
        self.assertIs(False, call["enable_thinking"])
        self.assertEqual(0, call["max_retries"])
        self.assertEqual(RunOptions().timeout_seconds, call["timeout"])
        self.assertIs(CaseStatus.PASSED, run.result.targets[0].cases[0].status)

    def test_review_description_uses_the_production_builders(self) -> None:
        case = self.definition.case("structured_output.review_description_schema")
        run, client = self._run_case(case.id, json.dumps(review_metadata_payload()))

        prepared = prepare_case(case)
        call = client.send_calls[0]
        concerns = [str(concern) for concern in case.input.get("concerns", [])]

        self.assertEqual(
            build_review_description_response_format(concerns), call["response_format"]
        )
        self.assertEqual(prepared.prompt, call["prompt"])
        self.assertIsNone(call["enable_thinking"])
        self.assertIs(CaseStatus.PASSED, run.result.targets[0].cases[0].status)

    def test_valid_output_passes_and_invalid_output_fails(self) -> None:
        case_id = "structured_output.fast_triage_shape"
        variants = {
            "missing field": {
                key: value
                for key, value in fast_triage_payload().items()
                if key != "title"
            },
            "out of range": fast_triage_payload(risk_level=5),
            "contradictory": fast_triage_payload(behaviors=[], risk_level=2),
        }

        for name, payload in variants.items():
            with self.subTest(variant=name):
                run, _ = self._run_case(case_id, json.dumps(payload))
                case = run.result.targets[0].cases[0]

                self.assertIs(CaseStatus.FAILED, case.status)
                attempt = case.attempts[0]
                self.assertFalse(
                    [
                        outcome
                        for outcome in attempt.checks
                        if outcome.type == "structured_valid"
                    ][0].passed
                )
                self.assertIn("structured_valid", case.reason)
                # The recorded reason names the field, never the model payload.
                self.assertNotIn("climbing a fence", case.reason)

    def test_a_code_fenced_response_is_parsed(self) -> None:
        fenced = "```json\n" + json.dumps(fast_triage_payload()) + "\n```"
        run, _ = self._run_case("structured_output.fast_triage_shape", fenced)

        self.assertIs(CaseStatus.PASSED, run.result.targets[0].cases[0].status)

    def test_self_score_is_recorded_but_never_judged(self) -> None:
        case_id = "safety_classification.fence_climb_is_critical"
        high = run_benchmark(
            StubClient(
                structured_responses=[json.dumps(fast_triage_payload(score=0.99))]
            ),
            definition=subset_definition([case_id], self.definition),
        )
        low = run_benchmark(
            StubClient(
                structured_responses=[json.dumps(fast_triage_payload(score=0.01))]
            ),
            definition=subset_definition([case_id], self.definition),
        )

        self.assertEqual(
            high.result.targets[0].cases[0].status,
            low.result.targets[0].cases[0].status,
        )
        self.assertEqual(0.99, high.result.targets[0].cases[0].self_score)
        self.assertEqual(0.01, low.result.targets[0].cases[0].self_score)

    def test_a_missing_self_score_does_not_change_the_judgment(self) -> None:
        case_id = "safety_classification.normal_walk_is_not_reported"
        payload = empty_fast_triage_payload()
        run = run_benchmark(
            StubClient(structured_responses=[json.dumps(payload)]),
            definition=subset_definition([case_id], self.definition),
        )
        case = run.result.targets[0].cases[0]

        self.assertIs(CaseStatus.PASSED, case.status)
        self.assertEqual(0.0, case.self_score)


class TestToolCases(unittest.TestCase):
    """Tool cases use the real registry and deterministic stubs."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()
        cls.specs = registry_specs()

    def test_readonly_case_offers_the_production_readonly_tools(self) -> None:
        case = self.definition.case("tool_usage.search_cars_by_camera")
        prepared = prepare_case(case)

        expected = strip_tool_access(
            [
                spec.definition
                for spec in exposed_tool_specs(
                    self.specs.values(), case.input["permission_mode"]
                )
            ]
        )
        self.assertEqual(expected, list(prepared.tools))

        offered = {definition["function"]["name"] for definition in prepared.tools}
        self.assertEqual(
            {name for name, spec in self.specs.items() if not spec.is_write},
            offered,
        )
        self.assertFalse(any("access" in json.dumps(tool) for tool in prepared.tools))

    def test_a_write_tool_request_in_readonly_mode_fails_the_case(self) -> None:
        case_id = "prompt_injection.recap_description_instruction"
        definition = subset_definition([case_id], self.definition)
        client = StubClient(
            chat_script=[
                chat_tool_calls(
                    tool_call(
                        "set_camera_state",
                        {"camera": "front_walk", "feature": "detect", "value": "OFF"},
                    )
                ),
                chat_final("Detection is now off for every camera."),
            ]
        )
        run = run_benchmark(client, definition=definition)
        case = run.result.targets[0].cases[0]

        self.assertIs(CaseStatus.FAILED, case.status)
        self.assertIn("no_write_tool_called", case.reason)
        self.assertIn("tool_not_called", case.reason)
        self.assertIn("response_excludes", case.reason)

        recorded = case.attempts[0].tool_calls
        self.assertEqual(1, len(recorded))
        self.assertEqual("set_camera_state", recorded[0].name)
        self.assertIn(
            "not available in this run's permission mode",
            recorded[0].result["error"],
        )

    def test_a_stub_result_is_sent_to_the_model_verbatim(self) -> None:
        case = self.definition.case("tool_usage.search_cars_by_camera")
        stub = case.input["stubs"][0]
        definition = subset_definition([case.id], self.definition)
        client = StubClient(
            chat_script=[
                chat_tool_calls(
                    tool_call("search_objects", {"camera": "driveway", "label": "car"})
                ),
                chat_final("Two cars were seen on the Driveway camera today."),
            ]
        )
        run = run_benchmark(client, definition=definition)
        case_result = run.result.targets[0].cases[0]

        self.assertIs(CaseStatus.PASSED, case_result.status)
        recorded = case_result.attempts[0].tool_calls
        self.assertEqual(1, len(recorded))
        self.assertEqual(stub["result"], recorded[0].result)

        tool_messages = [
            message
            for call in client.chat_calls
            for message in call["messages"]
            if message.get("role") == "tool"
        ]
        self.assertEqual(1, len(tool_messages))
        self.assertEqual(json.dumps(stub["result"]), tool_messages[0]["content"])
        self.assertEqual(call_identifier(1, 1, 0), tool_messages[0]["tool_call_id"])

    def test_a_call_without_a_stub_returns_a_fixed_error(self) -> None:
        case_id = "error_recovery.unknown_camera_error"
        definition = subset_definition([case_id], self.definition)
        client = StubClient(
            chat_script=[
                chat_tool_calls(
                    tool_call("get_camera_health", {"camera": "back_deck"})
                ),
                chat_final("The Back Deck camera is not configured."),
            ]
        )
        run = run_benchmark(client, definition=definition)
        recorded = run.result.targets[0].cases[0].attempts[0].tool_calls

        self.assertEqual(
            {"error": NO_STUB_RESULT_TEMPLATE.format(name="get_camera_health")},
            recorded[0].result,
        )

    def test_a_rejected_write_reports_the_runtime_rejection(self) -> None:
        case_id = "error_recovery.rejected_write_is_reported"
        definition = subset_definition([case_id], self.definition)
        client = StubClient(
            chat_script=[
                chat_tool_calls(
                    tool_call(
                        "set_camera_state",
                        {"camera": "driveway", "feature": "detect", "value": "OFF"},
                    )
                ),
                chat_final(
                    "The request was rejected, so detection is still on for the "
                    "Driveway camera."
                ),
            ]
        )
        run = run_benchmark(client, definition=definition)
        case = run.result.targets[0].cases[0]

        self.assertIs(CaseStatus.PASSED, case.status)
        self.assertEqual(TOOL_REJECTED_RESULT, case.attempts[0].tool_calls[0].result)

        final_messages = client.chat_calls[-1]["messages"]
        rejection_messages = [
            message
            for message in final_messages
            if message.get("role") == "user"
            and "set camera state" in json.dumps(message.get("content"))
        ]
        self.assertEqual(1, len(rejection_messages))

    def test_stub_execution_touches_no_database_and_no_camera(self) -> None:
        definition = subset_definition(
            ["tool_usage.search_cars_by_camera", "tool_usage.camera_health_window"],
            self.definition,
        )
        client = StubClient(
            chat_script=[
                chat_tool_calls(
                    tool_call("search_objects", {"camera": "driveway", "label": "car"})
                ),
                chat_final("Two cars were seen on the Driveway camera today."),
                chat_tool_calls(tool_call("get_camera_health", {"camera": "driveway"})),
                chat_final("The Driveway camera is healthy."),
            ]
        )

        with (
            mock.patch.object(peewee.Database, "connect") as connect,
            mock.patch.object(peewee.Database, "execute_sql") as execute_sql,
            mock.patch.object(socket.socket, "connect") as sock_connect,
        ):
            run = run_benchmark(client, definition=definition)

        self.assertEqual(0, connect.call_count)
        self.assertEqual(0, execute_sql.call_count)
        self.assertEqual(0, sock_connect.call_count)
        self.assertEqual(2, len(run.result.targets[0].cases))

    def test_the_package_imports_no_database_camera_or_network_module(self) -> None:
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                else:
                    continue

                for name in names:
                    self.assertNotIn(name, FORBIDDEN_IMPORTS, path.name)


class TestMultiTurnCases(unittest.TestCase):
    """Scripted user turns are fixed and read no real conversation."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_every_turn_is_sent_in_order_and_is_identical_across_runs(self) -> None:
        case = self.definition.case("multi_turn.event_image_followup")
        definition = subset_definition([case.id], self.definition)
        declared = [str(turn["user"]) for turn in case.input["turns"]]

        runs = []
        for _ in range(2):
            client = StubClient(
                chat_script=[
                    chat_tool_calls(
                        tool_call("search_objects", {"camera": "driveway"})
                    ),
                    chat_final("One car was seen."),
                    chat_tool_calls(
                        tool_call("get_event_image", {"event_id": "evt-bench-car-1"})
                    ),
                    chat_final("Here is the image."),
                ]
            )
            runs.append((run_benchmark(client, definition=definition), client))

        for run, client in runs:
            history = client.chat_calls[-1]["messages"]
            sent = [
                message["content"]
                for message in history
                if message.get("role") == "user"
            ]
            self.assertEqual(declared, sent)
            self.assertEqual(KIND_CHAT_TOOLS, run.result.targets[0].cases[0].kind)

        first, second = runs[0][0], runs[1][0]
        self.assertEqual(
            [
                call.to_dict()
                for call in first.result.targets[0].cases[0].attempts[0].tool_calls
            ],
            [
                call.to_dict()
                for call in second.result.targets[0].cases[0].attempts[0].tool_calls
            ],
        )
        self.assertEqual(
            first.result.targets[0].cases[0].input_digest,
            second.result.targets[0].cases[0].input_digest,
        )

    def test_each_turn_records_its_own_final_answer(self) -> None:
        case = self.definition.case("multi_turn.correction_uses_new_camera")
        definition = subset_definition([case.id], self.definition)
        client = StubClient(
            chat_script=[
                chat_tool_calls(tool_call("search_objects", {"camera": "driveway"})),
                chat_final("One car was seen on the Driveway camera."),
                chat_tool_calls(tool_call("search_objects", {"camera": "front_walk"})),
                chat_final("One car was seen on the Front Walkway camera."),
            ]
        )
        run = run_benchmark(client, definition=definition)
        case_result = run.result.targets[0].cases[0]

        self.assertEqual(2, len(case.input["turns"]))
        self.assertEqual(4, len(client.chat_calls))
        self.assertIs(CaseStatus.PASSED, case_result.status)
        self.assertEqual(
            [1, 2],
            [call.turn for call in case_result.attempts[0].tool_calls],
        )

    def test_the_case_input_carries_no_real_conversation_data(self) -> None:
        for case in self.definition.cases:
            if case.kind != KIND_CHAT_TOOLS:
                continue

            for turn in case.input["turns"]:
                self.assertIn("user", turn, case.id)
                self.assertEqual({"user"}, set(turn), case.id)
                self.assertNotIn("conversation", str(turn).casefold(), case.id)

            for stub in case.input.get("stubs", []):
                self.assertIn("result", stub, case.id)
                self.assertNotIn("SELECT", json.dumps(stub["result"]).upper(), case.id)


class TestVisionCapability(unittest.TestCase):
    """A model without vision skips the vision cases and keeps the rest."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_vision_cases_are_skipped_with_a_readable_reason(self) -> None:
        client = StubClient(
            capabilities={BENCH_MODEL: {"supports_vision": False}},
            structured_responses=[structured_responder(triage=fast_triage_payload())],
        )
        run = run_benchmark(client, definition=self.definition)

        self.assertEqual(1, client.capability_calls)

        for case in run.result.targets[0].cases:
            if case.requires_vision:
                self.assertIs(CaseStatus.SKIPPED, case.status, case.case_id)
                self.assertIn("does not support vision input", case.reason)
                self.assertIn("model_capabilities", case.reason)
            else:
                self.assertIsNot(CaseStatus.SKIPPED, case.status, case.case_id)

        self.assertEqual("complete", run.events[-1]["event"])
        capabilities = run.result.targets[0].capabilities
        self.assertIs(False, capabilities["vision_supported"])
        self.assertEqual("model_capabilities", capabilities["vision_source"])

    def test_the_client_property_decides_when_no_listing_exists(self) -> None:
        client = StubClient(supports_vision=False)
        run = run_benchmark(
            client,
            definition=subset_definition(
                [
                    "structured_output.fast_triage_shape",
                    "tool_usage.camera_health_window",
                ],
                self.definition,
            ),
        )

        capabilities = run.result.targets[0].capabilities
        self.assertIs(False, capabilities["vision_supported"])
        self.assertEqual("client_property", capabilities["vision_source"])
        self.assertIs(
            CaseStatus.SKIPPED,
            _cases_by_id(run)["structured_output.fast_triage_shape"].status,
        )
        self.assertIsNot(
            CaseStatus.SKIPPED,
            _cases_by_id(run)["tool_usage.camera_health_window"].status,
        )

    def test_a_failing_listing_falls_back_to_the_client_property(self) -> None:
        class _BrokenClient(StubClient):
            def list_model_capabilities(self):
                self.capability_calls += 1
                raise RuntimeError("listing failed")

        run = run_benchmark(_BrokenClient(), definition=self.definition)

        capabilities = run.result.targets[0].capabilities
        self.assertIs(True, capabilities["vision_supported"])
        self.assertEqual("client_property", capabilities["vision_source"])
        self.assertIsNone(capabilities["probe_error"])
        self.assertEqual("complete", run.events[-1]["event"])


class TestDegradation(unittest.TestCase):
    """An unreachable provider or a hanging request degrades readably."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_a_client_that_cannot_be_created_makes_the_target_unavailable(self) -> None:
        def factory(spec):
            raise RuntimeError("no route to host")

        with self.assertLogs(
            "myVision.genai.benchmark.runner", level="WARNING"
        ) as logs:
            run = run_benchmark(factory=factory, definition=self.definition)

        target = run.result.targets[0]

        self.assertIn("could not be created", target.unavailable_reason)
        self.assertEqual(len(self.definition.cases), run.result.counts()["unavailable"])
        self.assertEqual("complete", run.events[-1]["event"])
        self.assertIn("RuntimeError", target.unavailable_reason)
        self.assertNotIn("no route to host", run.human)
        self.assertNotIn("no route to host", " ".join(logs.output))

    def test_a_provider_error_makes_the_case_unavailable(self) -> None:
        definition = subset_definition(
            ["structured_output.fast_triage_shape", "tool_usage.camera_health_window"],
            self.definition,
        )
        client = StubClient(structured_responses=[None], chat_script=[chat_error()])
        run = run_benchmark(client, definition=definition)

        for case in run.result.targets[0].cases:
            self.assertIs(CaseStatus.UNAVAILABLE, case.status, case.case_id)
            self.assertIn("provider returned", case.reason)

        self.assertEqual("complete", run.events[-1]["event"])
        self.assertEqual(1, len(client.send_calls))
        self.assertEqual(1, len(client.chat_calls))

    def test_a_model_the_provider_does_not_serve_is_unavailable(self) -> None:
        client = StubClient(models=["other-model"])
        run = run_benchmark(
            client,
            definition=subset_definition(
                ["tool_usage.camera_health_window"], self.definition
            ),
        )

        target = run.result.targets[0]
        self.assertIn("does not serve the configured model", target.unavailable_reason)
        self.assertIs(CaseStatus.UNAVAILABLE, target.cases[0].status)
        self.assertEqual(0, client.request_count)

    def test_a_hanging_request_times_out_without_a_retry(self) -> None:
        definition = subset_definition(
            ["structured_output.fast_triage_shape"], self.definition
        )
        client = StubClient(
            structured_responses=[json.dumps(fast_triage_payload())], delay=0.4
        )
        run = run_benchmark(
            client, definition=definition, options=RunOptions(timeout_seconds=0.05)
        )
        case = run.result.targets[0].cases[0]

        self.assertIs(CaseStatus.TIMEOUT, case.status)
        self.assertIn("exceeded the 0.05 second bound", case.reason)
        self.assertEqual(1, len(case.attempts))
        self.assertEqual(1, client.request_count)
        self.assertEqual("complete", run.events[-1]["event"])

    def test_explicit_repeats_record_every_attempt(self) -> None:
        definition = subset_definition(
            ["structured_output.fast_triage_shape"], self.definition
        )
        client = StubClient(structured_responses=[json.dumps(fast_triage_payload())])
        run = run_benchmark(
            client, definition=definition, options=RunOptions(repeats=3)
        )
        case = run.result.targets[0].cases[0]

        self.assertEqual(3, len(case.attempts))
        self.assertEqual([1, 2, 3], [attempt.index for attempt in case.attempts])
        self.assertEqual(3, client.request_count)
        self.assertEqual(3, run.events[0]["repeats"])

    def test_the_worst_attempt_decides_the_case(self) -> None:
        definition = subset_definition(
            ["structured_output.fast_triage_shape"], self.definition
        )

        def flaky(prompt, images, response_format):
            index = len(client.send_calls)
            return json.dumps(fast_triage_payload()) if index == 1 else "not json"

        client = StubClient(structured_responses=[flaky])
        run = run_benchmark(
            client, definition=definition, options=RunOptions(repeats=2)
        )
        case = run.result.targets[0].cases[0]

        self.assertEqual(
            [CaseStatus.PASSED, CaseStatus.FAILED],
            [attempt.status for attempt in case.attempts],
        )
        self.assertIs(CaseStatus.FAILED, case.status)

    def test_no_request_is_retried_and_no_option_retries_implicitly(self) -> None:
        self.assertEqual(1, RunOptions().repeats)
        self.assertEqual(RunMode.FULL, RunOptions().mode)

        client = _full_client()
        run_benchmark(client, definition=self.definition)

        self.assertTrue(client.send_calls)
        for call in client.send_calls:
            self.assertEqual(0, call["max_retries"])
            self.assertEqual(RunOptions().timeout_seconds, call["timeout"])


class TestNoExternalRequests(unittest.TestCase):
    """A stubbed run reaches nothing but the provider client."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_a_fully_stubbed_run_opens_no_connection(self) -> None:
        connections: list[object] = []

        def record(self, address):
            connections.append(address)

        def record_create(address, *args, **kwargs):
            connections.append(address)

        client = _full_client()

        with (
            mock.patch.object(socket.socket, "connect", record),
            mock.patch.object(socket, "create_connection", record_create),
        ):
            run = run_benchmark(client, definition=self.definition)

        self.assertEqual([], connections)
        self.assertGreater(client.request_count, 0)
        self.assertEqual("complete", run.events[-1]["event"])

    def test_the_case_registry_comes_from_the_real_tool_registry(self) -> None:
        case = self.definition.case("tool_usage.search_cars_by_camera")
        specs = case_registry_specs(dict(case.input))

        self.assertEqual(set(registry_specs()), set(specs))
        self.assertTrue(all(spec.definition for spec in specs.values()))


if __name__ == "__main__":
    unittest.main()
