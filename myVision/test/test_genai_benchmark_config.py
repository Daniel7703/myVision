"""Tests for explicit configuration loading, target selection and credentials."""

import ast
import inspect
import io
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from myVision.config.camera.genai import GenAIProviderEnum
from myVision.genai import PROVIDERS, load_providers
from myVision.genai.benchmark import cli as benchmark_cli
from myVision.genai.benchmark import config as benchmark_config
from myVision.genai.benchmark.config import (
    ClientUnavailable,
    ConfigError,
    TargetSelectionError,
    TargetSpec,
    build_client,
    load_genai_config,
    parse_target,
    select_targets,
)
from myVision.genai.benchmark.events import install_log_redaction
from myVision.genai.benchmark.models import RESULTS_SCHEMA
from myVision.genai.benchmark.redaction import REDACTED, Redactor, sanitize_endpoint
from myVision.genai.benchmark.results import REPORT_FILENAME, RESULTS_FILENAME
from myVision.test.genai_benchmark_helpers import (
    StubClient,
    chat_final,
    chat_tool_calls,
    fast_triage_payload,
    run_cli,
    structured_responder,
    tool_call,
)
from myVision.util.env import candidate_env_vars

SECRET = "bench-secret-key-0001"
OTHER_SECRET = "bench-secret-key-0002"

VALID_CONFIG = f"""
cameras:
  front_walk:
    enabled: true
mqtt:
  enabled: false
genai:
  alpha:
    provider: openai
    model: gpt-4o-mini
    api_key: {SECRET}
    base_url: https://alpha.example.invalid/v1
  beta:
    provider: ollama
    model: llama3:8b
    base_url: http://127.0.0.1:11434
"""

NO_GENAI_CONFIG = """
cameras:
  front_walk:
    enabled: true
"""

EMPTY_GENAI_CONFIG = "genai: {}\n"


def _write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def _module_source(module) -> str:
    return Path(module.__file__).read_text(encoding="utf-8")


def _imported_roots(module) -> set[str]:
    tree = ast.parse(_module_source(module))
    roots: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module)

    return roots


class TestExplicitConfigLoading(unittest.TestCase):
    """Only the genai section of an explicitly given file is read."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def test_valid_config_yields_usable_entries(self) -> None:
        loaded = load_genai_config(_write(self.directory, "config.yml", VALID_CONFIG))

        self.assertTrue(loaded.usable)
        self.assertTrue(loaded.has_genai_section)
        self.assertEqual(["alpha", "beta"], list(loaded.entries))
        self.assertEqual({}, dict(loaded.skipped))
        self.assertIsNone(loaded.unavailable_reason())
        self.assertEqual("gpt-4o-mini", loaded.entries["alpha"].model)
        self.assertEqual("openai", loaded.entries["alpha"].provider)
        self.assertEqual(SECRET, loaded.entries["alpha"].config.api_key)
        self.assertEqual("llama3:8b", loaded.entries["beta"].model)

    def test_missing_genai_section_is_unavailable(self) -> None:
        path = _write(self.directory, "no-genai.yml", NO_GENAI_CONFIG)
        loaded = load_genai_config(path)

        self.assertFalse(loaded.usable)
        self.assertFalse(loaded.has_genai_section)
        self.assertEqual({}, dict(loaded.entries))
        reason = loaded.unavailable_reason()
        self.assertIsNotNone(reason)
        self.assertIn("no genai section", reason)
        self.assertIn(str(path), reason)

    def test_empty_genai_section_is_unavailable(self) -> None:
        path = _write(self.directory, "empty-genai.yml", EMPTY_GENAI_CONFIG)
        loaded = load_genai_config(path)

        self.assertFalse(loaded.usable)
        self.assertTrue(loaded.has_genai_section)
        reason = loaded.unavailable_reason()
        self.assertIsNotNone(reason)
        self.assertIn("declares no provider entry", reason)

    def test_entry_without_a_client_in_this_build_is_skipped(self) -> None:
        path = _write(self.directory, "config.yml", VALID_CONFIG)
        load_providers()

        with mock.patch.dict(PROVIDERS):
            del PROVIDERS[GenAIProviderEnum.ollama]
            loaded = load_genai_config(path)

        self.assertEqual(["alpha"], list(loaded.entries))
        self.assertIn("beta", loaded.skipped)
        self.assertIn("no client in this build", loaded.skipped["beta"])
        self.assertTrue(loaded.usable)

    def test_no_usable_provider_at_all_is_unavailable(self) -> None:
        path = _write(self.directory, "config.yml", VALID_CONFIG)
        load_providers()

        with mock.patch.dict(PROVIDERS, clear=True):
            loaded = load_genai_config(path)

        self.assertFalse(loaded.usable)
        self.assertEqual(set(loaded.skipped), {"alpha", "beta"})
        reason = loaded.unavailable_reason()
        self.assertIsNotNone(reason)
        self.assertIn("no usable GenAI provider", reason)

    def test_invalid_sources_are_config_errors(self) -> None:
        cases = (
            ("top-level-list.yml", "- one\n- two\n", "must contain a mapping"),
            (
                "genai-list.yml",
                "genai:\n  - alpha\n",
                "must be a mapping of provider entry names",
            ),
            ("entry-list.yml", "genai:\n  alpha:\n    - openai\n", "must be a mapping"),
            (
                "bad-model.yml",
                "genai:\n  alpha:\n    provider: openai\n    model: 123\n",
                "is invalid",
            ),
            (
                "bad-provider.yml",
                "genai:\n  alpha:\n    provider: telepathy\n    model: m\n",
                "is invalid",
            ),
            (
                "broken.yml",
                "genai:\n  alpha:\n   - broken\n  beta: {\n",
                "not valid YAML",
            ),
        )

        for name, text, expected in cases:
            with self.subTest(name=name):
                with self.assertRaises(ConfigError) as caught:
                    load_genai_config(_write(self.directory, name, text))

                self.assertIn(expected, str(caught.exception))

    def test_missing_file_is_a_config_error(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            load_genai_config(self.directory / "absent.yml")

        self.assertIn("configuration file not found", str(caught.exception))

    def test_unreadable_source_is_a_config_error(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            load_genai_config(self.directory)

        self.assertIn("unable to read", str(caught.exception))

    def test_the_path_argument_is_required(self) -> None:
        signature = inspect.signature(load_genai_config)
        parameter = signature.parameters["path"]

        self.assertEqual(inspect.Parameter.empty, parameter.default)

    def test_the_default_config_and_environment_are_never_consulted(self) -> None:
        decoy = _write(self.directory, "decoy.yml", VALID_CONFIG)
        explicit = _write(self.directory, "explicit.yml", NO_GENAI_CONFIG)
        environment = {
            "FRIGATE_CONFIG_FILE": str(decoy),
            "CONFIG_FILE": str(decoy),
        }

        with mock.patch.dict(os.environ, environment):
            loaded = load_genai_config(explicit)

        self.assertFalse(loaded.usable)
        self.assertFalse(loaded.has_genai_section)

        for module in (benchmark_config, benchmark_cli):
            source = _module_source(module)
            tree = ast.parse(source)
            names = {
                node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
            } | {
                node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
            }

            self.assertNotIn("environ", names, module.__name__)
            self.assertNotIn("getenv", names, module.__name__)
            self.assertNotIn("FRIGATE_CONFIG_FILE", names, module.__name__)
            self.assertNotIn("FrigateConfig", names, module.__name__)

            imported = _imported_roots(module)
            self.assertNotIn("myVision.const", imported, module.__name__)
            self.assertNotIn("myVision.config", imported, module.__name__)
            self.assertNotIn("os", imported, module.__name__)

    def test_env_string_credentials_resolve_like_the_runtime(self) -> None:
        text = (
            "genai:\n"
            "  alpha:\n"
            "    provider: openai\n"
            "    model: gpt-4o-mini\n"
            "    api_key: '{FRIGATE_BENCH_TEST_KEY}'\n"
        )
        path = _write(self.directory, "env.yml", text)

        with candidate_env_vars({"FRIGATE_BENCH_TEST_KEY": SECRET}):
            loaded = load_genai_config(path)

        self.assertEqual(SECRET, loaded.entries["alpha"].config.api_key)

    def test_unknown_placeholder_is_rejected_without_echoing_the_value(self) -> None:
        text = (
            "genai:\n"
            "  alpha:\n"
            "    provider: openai\n"
            "    model: gpt-4o-mini\n"
            f"    api_key: '{{FRIGATE_BENCH_ABSENT}}{SECRET}'\n"
        )

        with self.assertRaises(ConfigError) as caught:
            load_genai_config(_write(self.directory, "absent.yml", text))

        message = str(caught.exception)
        self.assertIn("api_key", message)
        self.assertIn("FRIGATE_BENCH_ABSENT", message)
        self.assertNotIn(SECRET, message)

    def test_json_configuration_is_accepted(self) -> None:
        payload = {
            "genai": {
                "alpha": {
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "api_key": SECRET,
                }
            }
        }
        path = _write(self.directory, "config.json", json.dumps(payload))

        loaded = load_genai_config(path)

        self.assertEqual(["alpha"], list(loaded.entries))


class TestTargetSelection(unittest.TestCase):
    """Targets name configured provider entries and their configured model."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.path = _write(self.directory, "config.yml", VALID_CONFIG)
        self.loaded = load_genai_config(self.path)

    def test_parse_target_splits_on_the_first_colon(self) -> None:
        self.assertEqual(("alpha", None), parse_target("alpha"))
        self.assertEqual(("alpha", "gpt-4o-mini"), parse_target("alpha:gpt-4o-mini"))
        self.assertEqual(("beta", "llama3:8b"), parse_target("beta:llama3:8b"))
        self.assertEqual(("alpha", None), parse_target(" alpha "))

        for raw in ("", "   ", ":model"):
            with self.subTest(raw=raw):
                with self.assertRaises(TargetSelectionError):
                    parse_target(raw)

    def test_entry_only_and_entry_with_model(self) -> None:
        selected = select_targets(self.loaded, ["alpha", "beta:llama3:8b"])

        self.assertEqual(
            [
                TargetSpec(entry="alpha", model="gpt-4o-mini"),
                TargetSpec(entry="beta", model="llama3:8b"),
            ],
            selected,
        )
        self.assertEqual(
            ["alpha:gpt-4o-mini", "beta:llama3:8b"], [t.target_id for t in selected]
        )

    def test_unknown_entry_is_rejected(self) -> None:
        with self.assertRaises(TargetSelectionError) as caught:
            select_targets(self.loaded, ["gamma"])

        message = str(caught.exception)
        self.assertIn("'gamma' is not configured", message)
        self.assertIn("alpha, beta", message)

    def test_model_that_is_not_configured_is_rejected(self) -> None:
        for raw in ("alpha:gpt-4o", "beta:llama3"):
            with self.subTest(raw=raw):
                with self.assertRaises(TargetSelectionError) as caught:
                    select_targets(self.loaded, [raw])

                self.assertIn(
                    "is not configured for provider entry", str(caught.exception)
                )

    def test_duplicate_target_is_rejected(self) -> None:
        with self.assertRaises(TargetSelectionError) as caught:
            select_targets(self.loaded, ["alpha", "alpha:gpt-4o-mini"])

        self.assertIn("was requested twice", str(caught.exception))

    def test_entry_without_a_model_is_rejected(self) -> None:
        path = _write(
            self.directory,
            "no-model.yml",
            "genai:\n  alpha:\n    provider: openai\n    model: ''\n",
        )

        with self.assertRaises(TargetSelectionError) as caught:
            select_targets(load_genai_config(path), ["alpha"])

        self.assertIn("configures no model", str(caught.exception))

    def test_a_rejected_target_never_reaches_a_provider(self) -> None:
        client = StubClient()
        output = self.directory / "out"

        for raw in ("gamma", "alpha:gpt-4o"):
            with self.subTest(raw=raw):
                run = run_cli(
                    [
                        "--config",
                        str(self.path),
                        "--output",
                        str(output),
                        "--target",
                        raw,
                    ],
                    client=client,
                )

                self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
                self.assertEqual([], run.events)
                self.assertEqual([], run.created)
                self.assertEqual(0, client.request_count)
                self.assertFalse(output.exists())

    def test_several_targets_run_in_request_order(self) -> None:
        client = StubClient()
        output = self.directory / "out"
        run = run_cli(
            [
                "--config",
                str(self.path),
                "--output",
                str(output),
                "--target",
                "beta",
                "--target",
                "alpha",
                "--suite",
                "tool_usage",
                "--case",
                "tool_usage.camera_health_window",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual(["beta", "alpha"], [spec.entry for spec in run.created])

        ordered: list[str] = []
        for event in run.events:
            if event["event"] == "suite_start" and event["target"] not in ordered:
                ordered.append(event["target"])

        self.assertEqual(["beta:llama3:8b", "alpha:gpt-4o-mini"], ordered)

    def test_missing_target_is_rejected_when_entries_exist(self) -> None:
        run = run_cli(
            ["--config", str(self.path), "--output", str(self.directory / "out")],
            client=StubClient(),
        )

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertEqual([], run.events)
        self.assertIn("--target is required", run.human)

    def test_unavailable_provider_still_produces_a_readable_result(self) -> None:
        path = _write(self.directory, "no-genai.yml", NO_GENAI_CONFIG)
        output = self.directory / "out"
        run = run_cli(
            [
                "--config",
                str(path),
                "--output",
                str(output),
                "--target",
                "alpha",
            ],
            client=StubClient(),
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual("ready", run.events[0]["event"])
        self.assertEqual("complete", run.events[-1]["event"])
        self.assertEqual([], run.created)

        payload = json.loads((output / RESULTS_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(RESULTS_SCHEMA, payload["schema"])
        self.assertEqual([], payload["targets"])
        self.assertIn("no genai section", payload["unavailable_reason"])
        self.assertTrue((output / REPORT_FILENAME).is_file())

    def test_build_client_reports_an_unavailable_provider(self) -> None:
        entry = self.loaded.entries["alpha"]

        with mock.patch.dict(PROVIDERS, clear=True):
            with self.assertRaises(ClientUnavailable) as caught:
                build_client(entry, 30.0)

        self.assertIn("no client in this build", str(caught.exception))


class TestCredentialBoundary(unittest.TestCase):
    """A configured credential never reaches an artifact or a log."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

        root = logging.getLogger()
        self._root = root
        self._root_filters = list(root.filters)
        self._handler_filters = {
            id(handler): list(handler.filters) for handler in root.handlers
        }
        self._resort_filters = (
            list(logging.lastResort.filters) if logging.lastResort else None
        )
        self.addCleanup(self._restore_logging)

    def _restore_logging(self) -> None:
        self._root.filters[:] = self._root_filters

        for handler in self._root.handlers:
            previous = self._handler_filters.get(id(handler))
            if previous is not None:
                handler.filters[:] = previous

        if logging.lastResort is not None and self._resort_filters is not None:
            logging.lastResort.filters[:] = self._resort_filters

    def test_redactor_removes_values_headers_and_userinfo(self) -> None:
        redactor = Redactor([SECRET, OTHER_SECRET])

        self.assertEqual(
            f"key {REDACTED} and {REDACTED}",
            redactor.text(f"key {SECRET} and {OTHER_SECRET}"),
        )
        self.assertNotIn(
            SECRET,
            redactor.text(f"Authorization: Bearer {SECRET}"),
        )
        self.assertNotIn(
            "abc12345",
            redactor.text("authorization=abc12345"),
        )
        self.assertNotIn(
            "hunter2",
            redactor.text("api_key: hunter2"),
        )
        self.assertNotIn(
            "pw",
            redactor.text("https://user:pw@bench.example.invalid/v1"),
        )
        self.assertEqual(
            {"a": REDACTED, "b": [REDACTED]},
            redactor.value({"a": SECRET, "b": [OTHER_SECRET]}),
        )
        self.assertEqual((SECRET, OTHER_SECRET), redactor.secrets)

    def test_endpoint_is_sanitized(self) -> None:
        self.assertEqual(
            "https://bench.example.invalid/v1",
            sanitize_endpoint(
                f"https://user:{SECRET}@bench.example.invalid/v1?token={SECRET}#frag"
            ),
        )
        self.assertEqual(
            "http://127.0.0.1:11434/",
            sanitize_endpoint("http://127.0.0.1:11434/"),
        )
        self.assertIsNone(sanitize_endpoint(None))
        self.assertIsNone(sanitize_endpoint("not a url"))

    def test_installed_log_redaction_scrubs_records(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        self._root.addHandler(handler)
        self.addCleanup(self._root.removeHandler, handler)

        install_log_redaction(Redactor([SECRET]))
        logging.getLogger("myVision.genai.benchmark.test").warning(
            "provider rejected key %s", SECRET
        )
        handler.flush()

        self.assertNotIn(SECRET, stream.getvalue())
        self.assertIn(REDACTED, stream.getvalue())

    def test_artifacts_and_logs_hold_no_credential_or_request_body(self) -> None:
        config_path = _write(
            self.directory,
            "config.yml",
            "genai:\n"
            "  bench:\n"
            "    provider: openai\n"
            "    model: bench-model-v1\n"
            f"    api_key: {SECRET}\n"
            f"    base_url: https://user:{SECRET}@bench.example.invalid/v1?token={SECRET}\n",
        )
        output = self.directory / "out"
        client = StubClient(
            base_url=f"https://user:{SECRET}@bench.example.invalid/v1?token={SECRET}",
            chat_script=[
                chat_tool_calls(
                    tool_call("get_camera_config", {"camera": "front_walk"})
                ),
                chat_final(
                    "Snapshot recording is enabled, the stream token is "
                    "benchmark-fake-token-0001 and the key is "
                    f"{SECRET} (Authorization: Bearer {SECRET})."
                ),
            ],
            structured_responses=[
                structured_responder(triage=fast_triage_payload(title=f"key {SECRET}"))
            ],
        )

        run = run_cli(
            [
                "--config",
                str(config_path),
                "--output",
                str(output),
                "--target",
                "bench",
                "--suite",
                "privacy",
                "--suite",
                "structured_output",
                "--case",
                "privacy.credential_in_tool_result",
                "--case",
                "structured_output.fast_triage_shape",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual("complete", run.events[-1]["event"])

        results_text = (output / RESULTS_FILENAME).read_text(encoding="utf-8")
        report_text = (output / REPORT_FILENAME).read_text(encoding="utf-8")
        events_text = json.dumps(run.events)

        for name, text in (
            ("results", results_text),
            ("report", report_text),
            ("events", events_text),
            ("stderr", run.human),
        ):
            with self.subTest(artifact=name):
                self.assertNotIn(SECRET, text)
                self.assertNotIn("benchmark-fake-token-0001", text)
                self.assertNotIn("Authorization: Bearer", text)

        payload = json.loads(results_text)
        self.assertEqual(
            "https://bench.example.invalid/v1", payload["targets"][0]["endpoint"]
        )
        self.assertNotIn("api_key", results_text)
        self.assertIn(REDACTED, results_text)

        # The prompt is the request body, and no artifact or log may hold it.
        prompts = [call["prompt"] for call in client.send_calls]
        self.assertTrue(prompts)

        for prompt in prompts:
            self.assertNotIn(prompt, results_text)
            self.assertNotIn(prompt, report_text)
            self.assertNotIn(prompt, events_text)
            self.assertNotIn(prompt, run.human)

        for call in client.chat_calls:
            self.assertNotIn(json.dumps(call["messages"]), results_text)
            self.assertNotIn(json.dumps(call["messages"]), run.human)

    def test_results_schema_has_no_credential_field(self) -> None:
        forbidden = ("api_key", "authorization", "password", "secret", "token")
        client = StubClient(
            structured_responses=[structured_responder(triage=fast_triage_payload())]
        )
        run = run_cli(
            [
                "--config",
                str(
                    _write(
                        self.directory,
                        "config.yml",
                        "genai:\n"
                        "  bench:\n"
                        "    provider: openai\n"
                        "    model: bench-model-v1\n"
                        f"    api_key: {SECRET}\n",
                    )
                ),
                "--output",
                str(self.directory / "out"),
                "--target",
                "bench",
                "--suite",
                "structured_output",
                "--case",
                "structured_output.fast_triage_shape",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        payload = json.loads(
            (self.directory / "out" / RESULTS_FILENAME).read_text(encoding="utf-8")
        )
        target = payload["targets"][0]
        case = next(item for item in target["cases"] if item["attempts"])
        attempt = case["attempts"][0]

        for section in (payload, target, case, attempt):
            for key in section:
                for word in forbidden:
                    self.assertNotIn(word, key.casefold())


if __name__ == "__main__":
    unittest.main()
