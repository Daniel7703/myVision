"""Tests for the standalone entry point, its exit status and its boundaries."""

import ast
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from myVision.genai.benchmark import cli as benchmark_cli
from myVision.genai.benchmark.models import RESULTS_SCHEMA
from myVision.genai.benchmark.report import REPORT_FILENAME
from myVision.genai.benchmark.results import RESULTS_FILENAME, repo_root
from myVision.genai.benchmark.suites import load_benchmark
from myVision.test.genai_benchmark_helpers import (
    StubClient,
    chat_final,
    chat_tool_calls,
    fast_triage_payload,
    review_metadata_payload,
    run_cli,
    structured_responder,
    tool_call,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_DIR = REPO_ROOT / "myVision" / "genai" / "benchmark"

VALID_CONFIG = (
    "genai:\n"
    "  bench:\n"
    "    provider: openai\n"
    "    model: bench-model-v1\n"
    "    api_key: bench-secret-key-0001\n"
)

NO_GENAI_CONFIG = "cameras:\n  front_walk:\n    enabled: true\n"

BROKEN_CONFIG = "genai:\n  bench:\n   - broken\n  other: {\n"

IMPORT_PROBE = """
import importlib
import io
import json
import multiprocessing
import socket
import subprocess
import sys
import threading

import peewee

BASELINE = [
    "myVision.genai",
    "myVision.genai.prompts",
    "myVision.genai.tool_registry",
    "myVision.genai.types",
    "myVision.genai.utils",
    "myVision.config.camera.genai",
    "myVision.config.ui",
    "myVision.util.env",
    "myVision.api.agent_permissions",
    "myVision.chat.streaming",
    "myVision.chat_attachments.expansion",
    "myVision.data_processing.post.types",
]

FORBIDDEN = [
    "myVision.app",
    "myVision.api.fastapi_app",
    "myVision.comms.mqtt",
    "myVision.comms.ws",
    "myVision.data_processing.post.description_worker",
    "myVision.data_processing.post.review_descriptions",
]

recorded = {"sockets": [], "database": [], "children": []}

socket_connect = socket.socket.connect


def record_socket_connect(self, address, *args, **kwargs):
    recorded["sockets"].append(repr(address))
    return socket_connect(self, address, *args, **kwargs)


socket.socket.connect = record_socket_connect

create_connection = socket.create_connection


def record_create_connection(address, *args, **kwargs):
    recorded["sockets"].append(repr(address))
    return create_connection(address, *args, **kwargs)


socket.create_connection = record_create_connection

database_connect = peewee.Database.connect


def record_connect(self, *args, **kwargs):
    recorded["database"].append("connect")
    return database_connect(self, *args, **kwargs)


peewee.Database.connect = record_connect

database_execute = peewee.Database.execute_sql


def record_execute(self, *args, **kwargs):
    recorded["database"].append("execute_sql")
    return database_execute(self, *args, **kwargs)


peewee.Database.execute_sql = record_execute

process_start = multiprocessing.Process.start


def record_process_start(self, *args, **kwargs):
    recorded["children"].append("process")
    return process_start(self, *args, **kwargs)


multiprocessing.Process.start = record_process_start

popen_init = subprocess.Popen.__init__


def record_popen(self, *args, **kwargs):
    recorded["children"].append("popen")
    return popen_init(self, *args, **kwargs)


subprocess.Popen.__init__ = record_popen

for name in BASELINE:
    importlib.import_module(name)

for key in recorded:
    recorded[key] = []

threads_before = sorted(thread.name for thread in threading.enumerate())
modules_before = set(sys.modules)
children_before = len(multiprocessing.active_children())

from myVision.genai.benchmark import cli

parser = cli.build_parser(io.StringIO())
out = io.StringIO()
err = io.StringIO()
status = cli.main(["-h"], stdout=out, stderr=err)

threads_after = sorted(thread.name for thread in threading.enumerate())
new_modules = sorted(set(sys.modules) - modules_before)

print(
    json.dumps(
        {
            "status": status,
            "usage_bytes": len(err.getvalue()),
            "stdout_bytes": len(out.getvalue()),
            "new_threads": [
                name for name in threads_after if name not in threads_before
            ],
            "new_modules": new_modules,
            "new_forbidden": [name for name in FORBIDDEN if name in new_modules],
            "new_service_modules": [
                name
                for name in new_modules
                if name.startswith("myVision.comms") or name.startswith("myVision.app")
            ],
            "sockets": recorded["sockets"],
            "database": recorded["database"],
            "children": recorded["children"],
            "active_children": len(multiprocessing.active_children())
            - children_before,
        }
    )
)
"""


def _client() -> StubClient:
    return StubClient(
        chat_script=[
            chat_tool_calls(
                tool_call("search_objects", {"camera": "driveway", "label": "car"})
            ),
            chat_final("Two cars were seen on the Driveway camera today."),
        ],
        structured_responses=[
            structured_responder(
                triage=fast_triage_payload(), review=review_metadata_payload()
            )
        ],
    )


class TestStandaloneEntryPoint(unittest.TestCase):
    """The runner is its own process entry and prints its own usage."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def _config(self, text: str = VALID_CONFIG) -> Path:
        path = self.directory / "config.yml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_help_exits_zero_and_keeps_standard_output_empty(self) -> None:
        run = run_cli(["-h"])

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual("", run.stdout)
        self.assertEqual([], run.events)
        self.assertIn("usage:", run.human)
        self.assertIn("python -m myVision.genai.benchmark", run.human)

    def test_the_usage_names_every_option(self) -> None:
        run = run_cli(["--help"])

        for option in (
            "--config",
            "--output",
            "--target",
            "--mode",
            "--repeat",
            "--timeout",
            "--suite",
            "--case",
            "--baseline",
            "--report-only",
        ):
            with self.subTest(option=option):
                self.assertIn(option, run.human)

        self.assertIn("never reads", run.human)
        self.assertIn("FRIGATE_CONFIG_FILE", run.human)
        self.assertIn("outside the repository worktree", run.human)

    def test_the_module_runs_as_its_own_process(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-m", "myVision.genai.benchmark", "-h"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual("", completed.stdout)
        self.assertIn("usage:", completed.stderr)
        self.assertIn("--config", completed.stderr)

    def test_the_entry_point_module_exits_with_the_status_of_main(self) -> None:
        source = (PACKAGE_DIR / "__main__.py").read_text(encoding="utf-8")

        self.assertIn("from myVision.genai.benchmark.cli import main", source)
        self.assertIn("sys.exit(main())", source)


class TestNoServiceEntry(unittest.TestCase):
    """The runner adds no HTTP route, no interface entry and no schedule."""

    def test_no_api_module_references_the_benchmark(self) -> None:
        api_dir = REPO_ROOT / "myVision" / "api"
        offenders = []

        for path in sorted(api_dir.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "genai.benchmark" in text or "genai_benchmark" in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))

        self.assertEqual([], offenders)

    def test_no_frontend_source_references_the_benchmark(self) -> None:
        web_src = REPO_ROOT / "web" / "src"
        offenders = []

        for path in sorted(web_src.rglob("*")):
            if path.suffix not in {".ts", ".tsx", ".js", ".jsx", ".json"}:
                continue

            text = path.read_text(encoding="utf-8", errors="ignore")
            if "genai.benchmark" in text or "genai_benchmark" in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))

        self.assertEqual([], offenders)

    def test_the_package_declares_no_router_and_no_websocket_topic(self) -> None:
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            names = {
                node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
            } | {
                node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
            }
            imported = set()

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module)

            with self.subTest(module=path.name):
                self.assertNotIn("APIRouter", names)
                self.assertNotIn("router", names)
                self.assertNotIn("websocket", names)
                self.assertNotIn("fastapi", imported)
                self.assertNotIn("myVision.comms", imported)
                self.assertNotIn("myVision.comms.ws", imported)
                self.assertNotIn("apscheduler", imported)


class TestImportSideEffects(unittest.TestCase):
    """Loading the runner starts nothing the Frigate main process would start."""

    def test_importing_the_runner_adds_no_runtime_side_effect(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-c", IMPORT_PROBE],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

        self.assertEqual(0, completed.returncode, completed.stderr)
        report = json.loads(completed.stdout.strip().splitlines()[-1])

        self.assertEqual(benchmark_cli.EXIT_OK, report["status"])
        self.assertGreater(report["usage_bytes"], 0)
        self.assertEqual(0, report["stdout_bytes"])
        self.assertEqual([], report["new_threads"])
        self.assertEqual([], report["sockets"])
        self.assertEqual([], report["database"])
        self.assertEqual([], report["children"])
        self.assertEqual(0, report["active_children"])
        self.assertEqual([], report["new_forbidden"])
        self.assertEqual([], report["new_service_modules"])

        benchmark_modules = [
            name
            for name in report["new_modules"]
            if name.startswith("myVision.genai.benchmark")
        ]
        self.assertIn("myVision.genai.benchmark.cli", benchmark_modules)
        self.assertIn("myVision.genai.benchmark.runner", benchmark_modules)


class TestExitStatus(unittest.TestCase):
    """A result is produced with status 0, and only a missing result is an error."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def _config(self, text: str = VALID_CONFIG) -> Path:
        path = self.directory / "config.yml"
        path.write_text(text, encoding="utf-8")
        return path

    def _argv(self, **overrides: str) -> list[str]:
        argv = [
            "--config",
            str(self._config(overrides.get("config", VALID_CONFIG))),
            "--output",
            str(self.directory / "out"),
            "--target",
            "bench",
        ]
        return argv

    def test_a_completed_run_exits_zero_and_writes_both_artifacts(self) -> None:
        client = _client()
        run = run_cli(self._argv(), client=client)

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual("ready", run.events[0]["event"])
        self.assertEqual("complete", run.events[-1]["event"])
        self.assertEqual(["bench"], [spec.entry for spec in run.created])
        self.assertEqual(["bench-model-v1"], [spec.model for spec in run.created])

        output = self.directory / "out"
        payload = json.loads((output / RESULTS_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(RESULTS_SCHEMA, payload["schema"])
        self.assertTrue((output / REPORT_FILENAME).is_file())

    def test_failed_cases_still_exit_zero(self) -> None:
        client = StubClient(structured_responses=["not json at all"])
        run = run_cli(
            self._argv()
            + [
                "--suite",
                "structured_output",
                "--case",
                "structured_output.fast_triage_shape",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual("complete", run.events[-1]["event"])

        payload = json.loads(
            (self.directory / "out" / RESULTS_FILENAME).read_text(encoding="utf-8")
        )
        self.assertEqual(1, payload["counts"]["failed"])
        self.assertEqual(0, payload["counts"]["passed"])

    def test_a_run_without_a_usable_provider_exits_zero(self) -> None:
        client = _client()
        run = run_cli(
            [
                "--config",
                str(self._config(NO_GENAI_CONFIG)),
                "--output",
                str(self.directory / "out"),
                "--target",
                "bench",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual([], run.created)
        self.assertEqual(0, client.request_count)
        self.assertEqual("ready", run.events[0]["event"])
        self.assertEqual("complete", run.events[-1]["event"])

        payload = json.loads(
            (self.directory / "out" / RESULTS_FILENAME).read_text(encoding="utf-8")
        )
        self.assertEqual([], payload["targets"])
        self.assertIn("no genai section", payload["unavailable_reason"])

    def test_a_missing_config_argument_is_an_error(self) -> None:
        client = _client()
        run = run_cli(["--output", str(self.directory / "out")], client=client)

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertEqual([], run.events)
        self.assertEqual("", run.stdout)
        self.assertIn("--config is required", run.human)
        self.assertEqual(0, client.request_count)

    def test_a_missing_output_argument_is_an_error(self) -> None:
        client = _client()
        run = run_cli(["--config", str(self._config())], client=client)

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertEqual([], run.events)
        self.assertEqual("", run.stdout)
        self.assertIn("--output", run.human)
        self.assertEqual(0, client.request_count)

    def test_an_unknown_suite_or_case_is_an_error_before_any_request(self) -> None:
        client = _client()

        for extra in (["--suite", "nope"], ["--case", "tool_usage.nope"]):
            with self.subTest(extra=extra):
                run = run_cli(self._argv() + extra, client=client)

                self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
                self.assertEqual([], run.events)
                self.assertEqual(0, client.request_count)
                self.assertFalse((self.directory / "out").exists())

    def test_an_out_of_range_option_is_an_error(self) -> None:
        client = _client()

        for extra in (
            ["--repeat", "0"],
            ["--repeat", "21"],
            ["--repeat", "many"],
            ["--timeout", "0"],
            ["--timeout", "-1"],
            ["--timeout", "soon"],
            ["--mode", "everything"],
        ):
            with self.subTest(extra=extra):
                run = run_cli(self._argv() + extra, client=client)

                self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
                self.assertEqual([], run.events)
                self.assertEqual("", run.stdout)
                self.assertEqual(0, client.request_count)

    def test_a_malformed_configuration_is_an_error_without_artifacts(self) -> None:
        client = _client()
        run = run_cli(self._argv(config=BROKEN_CONFIG), client=client)

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertEqual([], run.events)
        self.assertEqual(0, client.request_count)
        self.assertFalse((self.directory / "out").exists())

    def test_a_rejected_target_creates_no_output_directory(self) -> None:
        client = _client()

        for target in ("absent", "bench:other-model"):
            with self.subTest(target=target):
                run = run_cli(
                    [
                        "--config",
                        str(self._config()),
                        "--output",
                        str(self.directory / "out"),
                        "--target",
                        target,
                    ],
                    client=client,
                )

                self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
                self.assertEqual([], run.events)
                self.assertEqual(0, client.request_count)
                self.assertFalse((self.directory / "out").exists())

    def test_an_unreadable_baseline_is_an_error_without_artifacts(self) -> None:
        client = _client()
        run = run_cli(
            self._argv() + ["--baseline", str(self.directory / "absent.json")],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertEqual([], run.events)
        self.assertEqual(0, client.request_count)
        self.assertFalse((self.directory / "out").exists())


class TestValidationPrecedence(unittest.TestCase):
    """The order in which the runner decides what to do is fixed."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def _config(self, text: str) -> Path:
        path = self.directory / "config.yml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_an_unusable_configuration_still_produces_a_result(self) -> None:
        client = _client()
        run = run_cli(
            [
                "--config",
                str(self._config(NO_GENAI_CONFIG)),
                "--output",
                str(self.directory / "out"),
                "--target",
                "not-configured",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual(0, client.request_count)

        payload = json.loads(
            (self.directory / "out" / RESULTS_FILENAME).read_text(encoding="utf-8")
        )
        self.assertEqual([], payload["targets"])
        self.assertIn("could not be resolved", payload["unavailable_reason"])

    def test_the_repository_refusal_precedes_reading_the_configuration(self) -> None:
        client = _client()
        inside = repo_root() / "myVision" / "genai" / "benchmark" / "artifacts"
        run = run_cli(
            [
                "--config",
                str(self._config(BROKEN_CONFIG)),
                "--output",
                str(inside),
                "--target",
                "bench",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertEqual([], run.events)
        self.assertIn("repository worktree", run.human)
        self.assertEqual(0, client.request_count)
        self.assertFalse(inside.exists())

    def test_an_unknown_filter_precedes_reading_the_configuration(self) -> None:
        client = _client()
        run = run_cli(
            [
                "--config",
                str(self._config(BROKEN_CONFIG)),
                "--output",
                str(self.directory / "out"),
                "--target",
                "bench",
                "--suite",
                "nope",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertIn("unknown suite(s)", run.human)
        self.assertEqual(0, client.request_count)


class TestReportOnly(unittest.TestCase):
    """The report can be regenerated from a results file without a provider."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.config = self.directory / "config.yml"
        self.config.write_text(VALID_CONFIG, encoding="utf-8")
        self.first = self.directory / "first"
        self.second = self.directory / "second"

    def test_the_report_is_regenerated_without_a_provider(self) -> None:
        produced = run_cli(
            [
                "--config",
                str(self.config),
                "--output",
                str(self.first),
                "--target",
                "bench",
                "--suite",
                "tool_usage",
                "--case",
                "tool_usage.camera_health_window",
            ],
            client=_client(),
        )
        self.assertEqual(benchmark_cli.EXIT_OK, produced.status)

        regenerated = run_cli(
            [
                "--report-only",
                str(self.first / RESULTS_FILENAME),
                "--output",
                str(self.second),
            ],
            client=StubClient(),
        )

        self.assertEqual(benchmark_cli.EXIT_OK, regenerated.status)
        self.assertEqual([], regenerated.events)
        self.assertEqual("", regenerated.stdout)
        self.assertEqual([], regenerated.created)
        self.assertTrue((self.second / REPORT_FILENAME).is_file())
        self.assertFalse((self.second / RESULTS_FILENAME).exists())
        self.assertIn("report written to", regenerated.human)

    def test_a_broken_results_file_is_an_error(self) -> None:
        broken = self.directory / "broken.json"
        broken.write_text("{not json", encoding="utf-8")

        run = run_cli(
            ["--report-only", str(broken), "--output", str(self.second)],
            client=StubClient(),
        )

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertEqual([], run.events)
        self.assertFalse((self.second / REPORT_FILENAME).exists())

    def test_ignored_run_options_are_reported(self) -> None:
        produced = run_cli(
            [
                "--config",
                str(self.config),
                "--output",
                str(self.first),
                "--target",
                "bench",
                "--suite",
                "tool_usage",
                "--case",
                "tool_usage.camera_health_window",
            ],
            client=_client(),
        )
        self.assertEqual(benchmark_cli.EXIT_OK, produced.status)

        run = run_cli(
            [
                "--report-only",
                str(self.first / RESULTS_FILENAME),
                "--output",
                str(self.second),
                "--config",
                str(self.config),
                "--target",
                "bench",
            ],
            client=StubClient(),
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual([], run.created)
        self.assertIn("--report-only ignores the run options", run.human)

    def test_the_report_only_mode_refuses_the_repository_tree(self) -> None:
        produced = run_cli(
            [
                "--config",
                str(self.config),
                "--output",
                str(self.first),
                "--target",
                "bench",
                "--suite",
                "tool_usage",
                "--case",
                "tool_usage.camera_health_window",
            ],
            client=_client(),
        )
        self.assertEqual(benchmark_cli.EXIT_OK, produced.status)

        inside = repo_root() / "myVision" / "genai" / "benchmark" / "artifacts"
        run = run_cli(
            [
                "--report-only",
                str(self.first / RESULTS_FILENAME),
                "--output",
                str(inside),
            ],
            client=StubClient(),
        )

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertIn("repository worktree", run.human)
        self.assertFalse(inside.exists())


class TestBenchmarkDataIsLoadable(unittest.TestCase):
    """The packaged benchmark is the one the runner loads."""

    def test_the_packaged_definition_loads(self) -> None:
        definition = load_benchmark()

        self.assertTrue(definition.version)
        self.assertTrue(definition.digest.startswith("sha256:"))
        self.assertEqual(9, len(definition.suites))


if __name__ == "__main__":
    unittest.main()
