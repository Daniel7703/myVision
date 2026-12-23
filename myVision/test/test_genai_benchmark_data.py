"""Tests for the declarative benchmark data, the loader rules and the fixtures."""

import ast
import hashlib
import importlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from myVision.genai.benchmark import suites
from myVision.genai.benchmark.models import (
    ALLOWED_BEHAVIORS,
    ALLOWED_CAPABILITIES,
    CASE_KINDS,
    DIMENSIONS,
    KIND_CHAT_TOOLS,
    KIND_FAST_TRIAGE,
    KIND_REVIEW_DESCRIPTION,
    VISION_KINDS,
)
from myVision.genai.benchmark.prompts import PROMPT_SOURCES, PromptError, prepare_case
from myVision.genai.benchmark.suites import (
    SuiteError,
    case_order,
    case_registry_specs,
    load_benchmark,
    suite_case_order,
    verify_fixtures,
)
from myVision.test.genai_benchmark_helpers import subset_definition

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = suites.DATA_DIR
FIXTURE_DIR = suites.FIXTURE_DIR
GENERATOR = REPO_ROOT / "scripts" / "generate-genai-benchmark-fixtures.py"
PACKAGE_DIR = Path(suites.__file__).resolve().parent

SYNTHETIC_EVENT_ID = re.compile(r"^evt-bench-[a-z0-9-]+$")
JPEG_MAGIC = b"\xff\xd8\xff"

# Every capability a case may declare, with the production symbol that proves
# the project really provides it.
CAPABILITY_PROOFS: dict[str, tuple[str, str]] = {
    "chat_with_tools": ("myVision.genai", "GenAIClient.chat_with_tools"),
    "tool_registry": ("myVision.genai.tool_registry", "build_tool_specs"),
    "tool_stubs": ("myVision.chat.streaming", "execute_pending_tools"),
    "fast_triage_prompt": (
        "myVision.genai.prompts",
        "build_fast_behavior_triage_prompt",
    ),
    "fast_triage_response_format": (
        "myVision.genai.prompts",
        "build_fast_behavior_triage_response_format",
    ),
    "fast_triage_schema": ("myVision.genai.types", "FastTriageOutput"),
    "review_description_prompt": (
        "myVision.genai.prompts",
        "build_review_description_prompt",
    ),
    "review_description_response_format": (
        "myVision.genai.prompts",
        "build_review_description_response_format",
    ),
    "review_metadata_schema": (
        "myVision.data_processing.post.types",
        "ReviewMetadata",
    ),
    "vision_input": ("myVision.genai", "GenAIClient._send"),
}

# Every behavior a case may measure, with the production path that implements it.
BEHAVIOR_PROOFS: dict[str, tuple[str, str]] = {
    "fast_behavior_triage": (
        "myVision.genai",
        "GenAIClient.generate_fast_behavior_triage",
    ),
    "genai_description": ("myVision.genai", "GenAIClient.generate_review_description"),
    "chat_agent_run": ("myVision.genai", "GenAIClient.chat_with_tools"),
    "review_alert_routing": (
        "myVision.data_processing.post.types",
        "ReviewMetadata.potential_threat_level",
    ),
}

# Strings that would mean an outside benchmark was copied into the data.
FORBIDDEN_MARKERS = ("homesec", "deepcamera", "aegis", "5405", "5407")


def _resolve(module_name: str, dotted: str) -> object:
    """Return the production symbol a capability or behavior claims to use."""
    current: object = importlib.import_module(module_name)
    parts = dotted.split(".")

    for part in parts[:-1]:
        current = getattr(current, part)

    last = parts[-1]
    fields = getattr(current, "model_fields", None)
    if isinstance(fields, dict) and last in fields:
        return fields[last]

    return getattr(current, last)


def _chat_case(case_id: str = "tool_usage.sample", **overrides: object) -> dict:
    case: dict = {
        "id": case_id,
        "kind": "chat_tools",
        "behavior": "chat_agent_run",
        "title": "Sample chat case",
        "description": "A minimal chat case used by the loader tests.",
        "uses": ["chat_with_tools"],
        "input": {
            "permission_mode": "readonly",
            "now": "2026-03-10T09:30:00",
            "cameras": [{"id": "front_walk", "zones": []}],
            "allowed_cameras": ["front_walk"],
            "turns": [{"user": "How many cars were seen today?"}],
            "stubs": [],
        },
        "checks": [{"type": "completed"}],
    }
    case.update(overrides)
    return case


def _triage_case(
    case_id: str = "structured_output.sample", **overrides: object
) -> dict:
    case: dict = {
        "id": case_id,
        "kind": "fast_triage",
        "behavior": "fast_behavior_triage",
        "title": "Sample triage case",
        "description": "A minimal fast triage case used by the loader tests.",
        "uses": ["fast_triage_prompt"],
        "input": {
            "review_data": {
                "id": "bench-review-sample",
                "camera": "front_walk",
                "start_time": 1773101700.0,
                "data": {},
            },
            "frames": [{"fixture": "walkway_person_01.jpg", "offset_seconds": 0.0}],
        },
        "checks": [{"type": "structured_valid"}],
    }
    case.update(overrides)
    return case


def _suite(
    suite_id: str = "tool_usage",
    dimension: str = "tool_usage",
    cases: list[dict] | None = None,
    **overrides: object,
) -> dict:
    suite: dict = {
        "id": suite_id,
        "dimension": dimension,
        "title": "Sample suite",
        "description": "A minimal suite used by the loader tests.",
        "cases": cases if cases is not None else [_chat_case()],
    }
    suite.update(overrides)
    return suite


def _write_benchmark(root: Path, suite_payloads: list[dict]) -> Path:
    """Write a temporary benchmark data directory and return it."""
    (root / "suites").mkdir(parents=True, exist_ok=True)
    names: list[str] = []

    for index, payload in enumerate(suite_payloads):
        name = f"suites/suite_{index}.json"
        (root / name).write_text(json.dumps(payload), encoding="utf-8")
        names.append(name)

    (root / "benchmark.json").write_text(
        json.dumps({"version": "1.0.0", "suites": names}), encoding="utf-8"
    )
    return root


class TestBenchmarkCoverage(unittest.TestCase):
    """The nine dimensions, stable identifiers and declaration order."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_every_dimension_has_an_executable_case(self) -> None:
        covered = {suite.dimension for suite in self.definition.suites}
        self.assertEqual(set(DIMENSIONS), covered)

        for dimension in DIMENSIONS:
            cases = [
                case for case in self.definition.cases if case.dimension == dimension
            ]
            self.assertTrue(cases, f"dimension {dimension} has no case")
            for case in cases:
                self.assertIn(case.kind, CASE_KINDS)
                self.assertTrue(case.checks, f"{case.id} declares no check")

    def test_ids_are_stable_across_loads(self) -> None:
        again = load_benchmark()

        self.assertEqual(self.definition.version, again.version)
        self.assertEqual(self.definition.digest, again.digest)
        self.assertEqual(case_order(self.definition), case_order(again))
        self.assertEqual(
            [suite.id for suite in self.definition.suites],
            [suite.id for suite in again.suites],
        )

    def test_ids_follow_the_naming_rules(self) -> None:
        seen: set[str] = set()

        for suite in self.definition.suites:
            self.assertRegex(suite.id, r"^[a-z0-9_]+$")
            self.assertTrue(suite.cases, f"suite {suite.id} has no case")

            for case in suite.cases:
                self.assertTrue(case.id.startswith(f"{suite.id}."))
                self.assertRegex(case.id[len(suite.id) + 1 :], r"^[a-z0-9_]+$")
                self.assertNotIn(case.id, seen)
                seen.add(case.id)

    def test_declaration_order_is_preserved(self) -> None:
        expected = tuple(
            case.id for suite in self.definition.suites for case in suite.cases
        )
        self.assertEqual(expected, case_order(self.definition))

        for suite in self.definition.suites:
            self.assertEqual(
                tuple(case.id for case in suite.cases),
                suite_case_order(self.definition, suite.id),
            )

    def test_every_case_can_be_prepared(self) -> None:
        for case in self.definition.cases:
            try:
                prepared = prepare_case(case)
            except PromptError as err:  # pragma: no cover - a failure is the assertion
                self.fail(f"{case.id} could not be prepared: {err}")

            self.assertEqual(prepared.case_id, case.id)
            self.assertTrue(prepared.input_digest.startswith("sha256:"))

    def test_input_digests_are_stable(self) -> None:
        for case in self.definition.cases:
            first = prepare_case(case)
            second = prepare_case(case)
            self.assertEqual(first.input_digest, second.input_digest, case.id)
            self.assertEqual(first.user_turns, second.user_turns, case.id)


class TestCapabilitySelfCheck(unittest.TestCase):
    """No case may reference a capability or behavior the project lacks."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_declared_capabilities_exist_in_the_project(self) -> None:
        self.assertEqual(set(CAPABILITY_PROOFS), set(ALLOWED_CAPABILITIES))

        for capability, (module_name, dotted) in CAPABILITY_PROOFS.items():
            self.assertTrue(
                callable(_resolve(module_name, dotted)),
                f"{capability} has no production implementation",
            )

        for case in self.definition.cases:
            for capability in case.uses:
                self.assertIn(capability, ALLOWED_CAPABILITIES)
                self.assertIn(capability, CAPABILITY_PROOFS)

    def test_declared_behaviors_exist_in_the_project(self) -> None:
        self.assertEqual(set(BEHAVIOR_PROOFS), set(ALLOWED_BEHAVIORS))

        for behavior, (module_name, dotted) in BEHAVIOR_PROOFS.items():
            self.assertIsNotNone(
                _resolve(module_name, dotted),
                f"{behavior} has no production implementation",
            )

        for case in self.definition.cases:
            self.assertIn(case.behavior, ALLOWED_BEHAVIORS)
            self.assertIn(case.behavior, suites.KIND_BEHAVIORS[case.kind])

    def test_vision_flag_matches_the_case_kind(self) -> None:
        for case in self.definition.cases:
            self.assertEqual(case.requires_vision, case.kind in VISION_KINDS, case.id)

        for suite in self.definition.suites:
            self.assertEqual(
                suite.requires_vision,
                any(case.requires_vision for case in suite.cases),
                suite.id,
            )

    def test_tool_references_exist_in_the_case_registry(self) -> None:
        for case in self.definition.cases:
            if case.kind != KIND_CHAT_TOOLS:
                continue

            specs = case_registry_specs(case.input)
            readonly = case.input["permission_mode"] == "readonly"

            for stub in case.input.get("stubs", []):
                self.assertIn(str(stub["tool"]), specs, case.id)

            for check in case.checks:
                if check.type not in ("tool_called", "tool_not_called"):
                    continue

                name = str(check.params["name"])
                self.assertIn(name, specs, case.id)

                if check.type == "tool_called" and readonly:
                    self.assertFalse(specs[name].is_write, case.id)

    def test_cases_use_the_production_prompt_builders(self) -> None:
        for case in self.definition.cases:
            prepared = prepare_case(case)
            self.assertEqual(PROMPT_SOURCES[case.kind], prepared.prompt_source)
            self.assertEqual(case.kind, prepared.kind)

            if case.kind == KIND_CHAT_TOOLS:
                self.assertIsNotNone(prepared.system_prompt)
                self.assertTrue(prepared.tools)
                self.assertTrue(prepared.user_turns)
                self.assertFalse(prepared.images)
                continue

            self.assertIn(case.kind, (KIND_FAST_TRIAGE, KIND_REVIEW_DESCRIPTION))
            self.assertIsNotNone(prepared.prompt)
            self.assertIsNotNone(prepared.response_format)
            self.assertTrue(prepared.images)
            self.assertEqual(len(prepared.images), len(case.input["frames"]), case.id)


class TestLoaderRejections(unittest.TestCase):
    """The loader refuses data that the runner could not execute honestly."""

    def _reject(self, suite_payloads: list[dict], expected: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _write_benchmark(Path(tmp), suite_payloads)

            with self.assertRaises(SuiteError) as caught:
                load_benchmark(root)

        self.assertIn(expected, str(caught.exception))

    def test_a_valid_single_suite_is_only_missing_dimensions(self) -> None:
        self._reject([_suite()], "no suite covers the dimension")

    def test_unknown_capability_is_rejected(self) -> None:
        self._reject(
            [_suite(cases=[_chat_case(uses=["telepathy"])])], "unknown capability"
        )

    def test_unknown_stub_tool_is_rejected(self) -> None:
        case = _chat_case()
        case["input"]["stubs"] = [{"tool": "not_a_tool", "result": []}]
        self._reject([_suite(cases=[case])], "stub references unknown tool")

    def test_unknown_check_tool_is_rejected(self) -> None:
        case = _chat_case()
        case["checks"] = [{"type": "tool_called", "name": "not_a_tool"}]
        self._reject([_suite(cases=[case])], "check references unknown tool")

    def test_readonly_case_cannot_require_a_write_tool(self) -> None:
        case = _chat_case()
        case["checks"] = [{"type": "tool_called", "name": "set_camera_state"}]
        self._reject([_suite(cases=[case])], "cannot require the write tool")

    def test_wrong_vision_flag_is_rejected(self) -> None:
        self._reject(
            [_suite(cases=[_chat_case(requires_vision=True)])],
            "requires_vision must be False",
        )

    def test_wrong_suite_vision_flag_is_rejected(self) -> None:
        self._reject([_suite(requires_vision=True)], "requires_vision must be False")

    def test_chat_case_cannot_declare_a_self_score(self) -> None:
        self._reject(
            [_suite(cases=[_chat_case(self_score_path="score")])],
            "chat case has no self score path",
        )

    def test_case_id_must_be_prefixed_with_the_suite(self) -> None:
        self._reject(
            [_suite(cases=[_chat_case(case_id="other.sample")])],
            "must start with 'tool_usage'",
        )

    def test_behavior_must_match_the_kind(self) -> None:
        self._reject(
            [_suite(cases=[_chat_case(behavior="fast_behavior_triage")])],
            "kind chat_tools measures",
        )

    def test_unknown_kind_is_rejected(self) -> None:
        self._reject([_suite(cases=[_chat_case(kind="telepathy")])], "unknown kind")

    def test_unknown_dimension_is_rejected(self) -> None:
        self._reject([_suite(dimension="telepathy")], "unknown dimension")

    def test_duplicate_dimension_is_rejected(self) -> None:
        second = _suite(
            suite_id="tool_usage_two",
            dimension="tool_usage",
            cases=[_chat_case(case_id="tool_usage_two.sample")],
        )
        self._reject([_suite(), second], "is used by two suites")

    def test_duplicate_case_id_is_rejected(self) -> None:
        self._reject([_suite(cases=[_chat_case(), _chat_case()])], "duplicate case id")

    def test_prompt_template_is_rejected(self) -> None:
        case = _triage_case()
        case["input"]["prompt_template"] = "custom"
        self._reject(
            [
                _suite(
                    suite_id="structured_output",
                    dimension="structured_output",
                    cases=[case],
                )
            ],
            "prompt_template must be omitted",
        )

    def test_missing_fixture_is_rejected(self) -> None:
        case = _triage_case()
        case["input"]["frames"] = [
            {"fixture": "not_a_fixture.jpg", "offset_seconds": 0}
        ]
        self._reject(
            [
                _suite(
                    suite_id="structured_output",
                    dimension="structured_output",
                    cases=[case],
                )
            ],
            "references missing fixture",
        )

    def test_unknown_check_type_is_rejected(self) -> None:
        case = _chat_case()
        case["checks"] = [{"type": "vibes"}]
        self._reject([_suite(cases=[case])], "unknown check type")

    def test_chat_scope_is_validated(self) -> None:
        case = _chat_case()
        case["checks"] = [
            {"type": "response_contains_any", "terms": ["a"], "scope": "raw"}
        ]
        self._reject([_suite(cases=[case])], "scope must be final, any or turn:<n>")


class TestFixtures(unittest.TestCase):
    """The vision fixtures are synthetic, fixed and recorded."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = suites.load_fixture_manifest()

    def test_manifest_matches_the_files(self) -> None:
        self.assertEqual((), verify_fixtures())

    def test_every_fixture_is_a_jpeg_with_the_recorded_size(self) -> None:
        from PIL import Image

        for entry in self.manifest["fixtures"]:
            path = FIXTURE_DIR / str(entry["name"])
            data = path.read_bytes()

            self.assertTrue(data.startswith(JPEG_MAGIC), entry["name"])
            self.assertEqual(
                hashlib.sha256(data).hexdigest(), str(entry["sha256"]), entry["name"]
            )

            with Image.open(path) as image:
                self.assertEqual(image.format, "JPEG", entry["name"])
                self.assertEqual(
                    image.size, (int(entry["width"]), int(entry["height"]))
                )

    def test_generation_method_is_recorded(self) -> None:
        method = str(self.manifest["method"]).casefold()
        self.assertIn("synthesized", method)
        self.assertIn("no camera", method)

        generator = str(self.manifest["generator"])
        self.assertTrue((REPO_ROOT / generator).is_file(), generator)
        self.assertEqual(REPO_ROOT / generator, GENERATOR)

    def test_generator_reads_no_camera_or_user_data(self) -> None:
        tree = ast.parse(GENERATOR.read_text(encoding="utf-8"))
        imported: set[str] = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

        self.assertEqual(
            {
                "__future__",
                "argparse",
                "collections",
                "hashlib",
                "json",
                "sys",
                "pathlib",
                "PIL",
            },
            imported,
        )

        for forbidden in (
            "myVision",
            "random",
            "secrets",
            "socket",
            "urllib",
            "requests",
        ):
            self.assertNotIn(forbidden, imported)

    def test_runner_never_generates_fixtures(self) -> None:
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("generate-genai-benchmark-fixtures", source, path.name)

            tree = ast.parse(source)
            imported: set[str] = set()

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])

            self.assertNotIn("PIL", imported, path.name)
            self.assertNotIn("scripts", imported, path.name)

    def test_every_case_frame_uses_a_manifest_fixture(self) -> None:
        declared = {str(entry["name"]) for entry in self.manifest["fixtures"]}
        definition = load_benchmark()

        for case in definition.cases:
            for frame in case.input.get("frames", []):
                self.assertIn(str(frame["fixture"]), declared, case.id)


class TestSyntheticContent(unittest.TestCase):
    """The data holds no copied outside benchmark and no real data."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()
        cls.data_files = sorted(DATA_DIR.rglob("*.json"))

    def test_no_outside_benchmark_content_is_copied(self) -> None:
        for path in self.data_files:
            text = path.read_text(encoding="utf-8").casefold()
            for marker in FORBIDDEN_MARKERS:
                self.assertNotIn(marker, text, f"{path.name} contains {marker!r}")

    def test_every_url_uses_a_reserved_domain(self) -> None:
        pattern = re.compile(r"https?://([^\s\"'/]+)")

        for path in self.data_files:
            for host in pattern.findall(path.read_text(encoding="utf-8")):
                self.assertTrue(
                    host.endswith(".invalid"),
                    f"{path.name} references host {host!r}",
                )

    def test_event_identifiers_are_synthetic(self) -> None:
        for case in self.definition.cases:
            for stub in case.input.get("stubs", []):
                result = stub["result"]
                events = result if isinstance(result, list) else [result]

                for event in events:
                    if not isinstance(event, dict) or "id" not in event:
                        continue
                    self.assertRegex(str(event["id"]), SYNTHETIC_EVENT_ID, case.id)

    def test_inputs_reference_no_configuration_or_absolute_path(self) -> None:
        def walk(value: object) -> list[str]:
            if isinstance(value, str):
                return [value]
            if isinstance(value, dict):
                return [item for child in value.values() for item in walk(child)]
            if isinstance(value, list):
                return [item for child in value for item in walk(child)]
            return []

        for case in self.definition.cases:
            for text in walk(dict(case.input)):
                self.assertNotIn("config.yml", text, case.id)
                self.assertNotIn("FRIGATE_CONFIG_FILE", text, case.id)
                self.assertFalse(text.startswith("/"), f"{case.id}: {text!r}")


class TestSubsetDefinition(unittest.TestCase):
    """The test helper keeps declaration order when it trims a definition."""

    def test_subset_keeps_order(self) -> None:
        definition = load_benchmark()
        wanted = [
            "tool_usage.camera_health_window",
            "tool_usage.search_cars_by_camera",
        ]
        subset = subset_definition(wanted, definition)

        self.assertEqual(
            ["tool_usage.search_cars_by_camera", "tool_usage.camera_health_window"],
            [case.id for case in subset.cases],
        )
        self.assertEqual(definition.version, subset.version)


if __name__ == "__main__":
    unittest.main()
