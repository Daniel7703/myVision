"""Tests for results, the static report, baseline comparison and reruns."""

import json
import tempfile
import unittest
from pathlib import Path

from myVision.genai.benchmark import cli as benchmark_cli
from myVision.genai.benchmark.models import RESULTS_SCHEMA, CaseStatus
from myVision.genai.benchmark.redaction import REDACTED, Redactor
from myVision.genai.benchmark.report import (
    NON_BLOCKING_NOTE,
    REPORT_FILENAME,
    render_report,
    write_report,
)
from myVision.genai.benchmark.results import (
    COMPARISON_NOTE,
    RESULTS_FILENAME,
    OutputError,
    ResultsError,
    compare_results,
    ensure_output_dir,
    is_inside_repo,
    load_results,
    repo_root,
    write_results,
)
from myVision.genai.benchmark.runner import RunOptions
from myVision.genai.benchmark.suites import load_benchmark
from myVision.test.genai_benchmark_helpers import (
    StubClient,
    chat_final,
    chat_tool_calls,
    fast_triage_payload,
    review_metadata_payload,
    run_benchmark,
    run_cli,
    structured_responder,
    subset_definition,
    tool_call,
)

RUN_FIELDS = {
    "schema",
    "benchmark_version",
    "cases_digest",
    "mode",
    "started_at",
    "finished_at",
    "duration_ms",
    "repeats",
    "timeout_seconds",
    "environment",
    "prompt_sources",
    "tool_registry_digest",
    "suites",
    "counts",
    "targets",
    "unavailable_reason",
    "comparison",
}
TARGET_FIELDS = {
    "target_id",
    "provider",
    "model",
    "endpoint",
    "capabilities",
    "unavailable_reason",
    "counts",
    "cases",
}
CASE_FIELDS = {
    "suite_id",
    "case_id",
    "dimension",
    "behavior",
    "kind",
    "requires_vision",
    "status",
    "duration_ms",
    "reason",
    "prompt_source",
    "input_digest",
    "self_score",
    "self_score_reference_only",
    "attempts",
}
ATTEMPT_FIELDS = {
    "index",
    "status",
    "duration_ms",
    "reason",
    "checks",
    "tool_calls",
    "response_excerpt",
    "self_score",
    "input_digest",
}

VERDICT_FIELDS = {
    "acceptable",
    "failed",
    "pass_rate",
    "passed",
    "qualified",
    "threshold",
    "verdict",
}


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


class TestOutputLocation(unittest.TestCase):
    """Artifacts never land inside the repository worktree."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def test_the_repository_root_is_detected(self) -> None:
        root = repo_root()

        self.assertTrue((root / ".git").exists())
        self.assertTrue(is_inside_repo(root))
        self.assertTrue(is_inside_repo(root / "myVision" / "genai" / "benchmark"))
        self.assertFalse(is_inside_repo(self.directory))

    def test_a_directory_inside_the_repository_is_refused(self) -> None:
        nested = repo_root() / "myVision" / "genai" / "benchmark" / "artifacts"

        for candidate in (repo_root(), nested):
            with self.subTest(path=str(candidate)):
                with self.assertRaises(OutputError) as caught:
                    ensure_output_dir(candidate)

                self.assertIn("repository worktree", str(caught.exception))

        self.assertFalse(nested.exists())

    def test_a_directory_outside_the_repository_is_created(self) -> None:
        target = self.directory / "nested" / "run"
        resolved = ensure_output_dir(target)

        self.assertTrue(resolved.is_dir())
        self.assertEqual(target.resolve(), resolved)

    def test_a_file_path_is_refused(self) -> None:
        path = self.directory / "not-a-directory"
        path.write_text("x", encoding="utf-8")

        with self.assertRaises(OutputError) as caught:
            ensure_output_dir(path)

        self.assertIn("unable to create", str(caught.exception))

    def test_the_command_line_refuses_the_repository_tree(self) -> None:
        client = _client()
        inside = repo_root() / "myVision" / "genai" / "benchmark" / "artifacts"
        run = run_cli(
            [
                "--config",
                str(self._config()),
                "--output",
                str(inside),
                "--target",
                "bench",
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_ERROR, run.status)
        self.assertEqual([], run.events)
        self.assertEqual(0, client.request_count)
        self.assertIn("repository worktree", run.human)
        self.assertFalse(inside.exists())

    def _config(self) -> Path:
        path = self.directory / "config.yml"
        path.write_text(
            "genai:\n  bench:\n    provider: openai\n    model: bench-model-v1\n",
            encoding="utf-8",
        )
        return path


class TestResultsFile(unittest.TestCase):
    """The results file is complete, machine readable and reloadable."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def test_every_documented_field_is_written(self) -> None:
        run = run_benchmark(_client(), definition=self.definition)
        payload = run.result.to_dict()

        self.assertEqual(RESULTS_SCHEMA, payload["schema"])
        self.assertTrue(RUN_FIELDS.issubset(payload))

        for suite in payload["suites"]:
            self.assertTrue(
                {
                    "id",
                    "dimension",
                    "title",
                    "requires_vision",
                    "selected",
                    "skip_reason",
                    "case_ids",
                }.issubset(suite)
            )

        for target in payload["targets"]:
            self.assertTrue(TARGET_FIELDS.issubset(target))

            for case in target["cases"]:
                self.assertTrue(CASE_FIELDS.issubset(case), case["case_id"])

                for attempt in case["attempts"]:
                    self.assertTrue(ATTEMPT_FIELDS.issubset(attempt), case["case_id"])

                    for check in attempt["checks"]:
                        self.assertEqual({"type", "passed", "detail"}, set(check))

                    for call in attempt["tool_calls"]:
                        self.assertEqual(
                            {"name", "arguments", "turn", "iteration", "result"},
                            set(call),
                        )

    def test_the_written_file_reloads(self) -> None:
        run = run_benchmark(_client(), definition=self.definition)
        output = ensure_output_dir(self.directory / "out")
        path = write_results(output, run.result.to_dict(), Redactor())

        self.assertEqual(RESULTS_FILENAME, path.name)
        reloaded = load_results(path)

        self.assertEqual(run.result.to_dict(), reloaded)
        self.assertEqual(run.result.cases_digest, reloaded["cases_digest"])

    def test_a_foreign_or_broken_file_is_refused(self) -> None:
        broken = self.directory / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        foreign = self.directory / "foreign.json"
        foreign.write_text(json.dumps({"schema": "something-else"}), encoding="utf-8")
        listy = self.directory / "list.json"
        listy.write_text("[]", encoding="utf-8")

        for path, expected in (
            (self.directory / "absent.json", "results file not found"),
            (broken, "not valid JSON"),
            (foreign, "not a benchmark results file"),
            (listy, "does not hold a results object"),
        ):
            with self.subTest(path=path.name):
                with self.assertRaises(ResultsError) as caught:
                    load_results(path)

                self.assertIn(expected, str(caught.exception))


class TestReport(unittest.TestCase):
    """The report is self-contained and derived only from the results."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def test_the_report_is_regenerated_from_the_results_file(self) -> None:
        run = run_benchmark(_client(), definition=self.definition)
        output = ensure_output_dir(self.directory / "out")
        payload = run.result.to_dict()
        write_results(output, payload, Redactor())
        written = write_report(output, payload, Redactor())

        self.assertEqual(REPORT_FILENAME, written.name)
        reloaded = load_results(output / RESULTS_FILENAME)
        self.assertEqual(written.read_text(encoding="utf-8"), render_report(reloaded))

    def test_the_report_references_no_external_resource(self) -> None:
        run = run_benchmark(_client(), definition=self.definition)
        text = render_report(run.result.to_dict())

        self.assertTrue(text.startswith("<!DOCTYPE html>"))
        self.assertIn("<style>", text)
        for marker in ("<script", "<link", "<img", "src=", "href=", "@import", "url("):
            self.assertNotIn(marker, text, marker)

    def test_the_report_holds_no_credential_and_no_conversation_body(self) -> None:
        case_id = "tool_usage.search_cars_by_camera"
        definition = subset_definition([case_id], self.definition)
        client = _client()
        secret = "bench-secret-key-0001"
        run = run_benchmark(
            client,
            definition=definition,
            redactor=Redactor([secret]),
        )
        payload = run.result.to_dict()
        text = render_report(payload, Redactor([secret]))

        self.assertNotIn(secret, text)

        history = client.chat_calls[-1]["messages"]
        system_prompt = history[0]["content"]
        user_turn = history[1]["content"]

        self.assertNotIn(system_prompt, text)
        self.assertNotIn(user_turn, text)
        self.assertIn("search_objects", text)
        self.assertIn(NON_BLOCKING_NOTE.split(".")[0], text)

    def test_the_report_scrubs_a_credential_that_reached_the_payload(self) -> None:
        payload = {
            "schema": RESULTS_SCHEMA,
            "benchmark_version": "1.0.0",
            "cases_digest": "sha256:0",
            "targets": [
                {
                    "target_id": "bench:bench-model-v1",
                    "cases": [
                        {
                            "case_id": "x.y",
                            "status": "failed",
                            "reason": f"the model echoed {SECRET_VALUE}",
                        }
                    ],
                }
            ],
        }
        text = render_report(payload, Redactor([SECRET_VALUE]))

        self.assertNotIn(SECRET_VALUE, text)
        self.assertIn(REDACTED, text)

    def test_the_report_without_targets_is_readable(self) -> None:
        payload = {
            "schema": RESULTS_SCHEMA,
            "benchmark_version": "1.0.0",
            "cases_digest": "sha256:0",
            "unavailable_reason": "no usable GenAI provider is configured",
            "targets": [],
        }
        text = render_report(payload)

        self.assertIn("no usable GenAI provider is configured", text)
        self.assertIn("No target produced a result.", text)


SECRET_VALUE = "bench-secret-key-0001"


class TestBaselineComparison(unittest.TestCase):
    """A comparison lists findings and never judges a run."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def _run(self, *, failing: bool):
        case_id = "structured_output.fast_triage_shape"
        definition = subset_definition([case_id], self.definition)
        response = "not json at all" if failing else json.dumps(fast_triage_payload())
        client = StubClient(structured_responses=[response])
        return run_benchmark(client, definition=definition)

    def test_a_case_that_got_worse_is_listed_for_review(self) -> None:
        before = self._run(failing=False).result.to_dict()
        after = self._run(failing=True).result.to_dict()
        comparison = compare_results(before, after)

        self.assertEqual(1, comparison["regression_count"])
        target = comparison["targets"][0]
        self.assertEqual(1, len(target["regressions"]))

        finding = target["regressions"][0]
        self.assertEqual("structured_output.fast_triage_shape", finding["case_id"])
        self.assertEqual("structured_output", finding["suite_id"])
        self.assertEqual("passed", finding["before"])
        self.assertEqual("failed", finding["after"])
        self.assertTrue(finding["after_reason"])
        self.assertEqual(COMPARISON_NOTE, comparison["note"])
        self.assertTrue(comparison["version_match"])
        self.assertTrue(comparison["digest_match"])

    def test_a_case_that_got_better_is_listed_as_an_improvement(self) -> None:
        before = self._run(failing=True).result.to_dict()
        after = self._run(failing=False).result.to_dict()
        comparison = compare_results(before, after)

        self.assertEqual(0, comparison["regression_count"])
        self.assertEqual(1, len(comparison["targets"][0]["improvements"]))
        self.assertEqual([], comparison["targets"][0]["regressions"])

    def test_the_comparison_carries_no_verdict_and_no_threshold(self) -> None:
        before = self._run(failing=False).result.to_dict()
        after = self._run(failing=True).result.to_dict()
        comparison = compare_results(before, after)

        self.assertEqual(VERDICT_FIELDS & set(comparison), set())

        for target in comparison["targets"]:
            self.assertEqual(VERDICT_FIELDS & set(target), set())

        self.assertIn("No pass rate threshold is applied", comparison["note"])
        self.assertIn("never judged", comparison["note"])

    def test_a_lower_pass_rate_does_not_fail_the_run(self) -> None:
        baseline = self._run(failing=False).result.to_dict()
        output = self.directory / "out"
        config = self.directory / "config.yml"
        config.write_text(
            "genai:\n  bench:\n    provider: openai\n    model: bench-model-v1\n",
            encoding="utf-8",
        )
        baseline_path = self.directory / "baseline.json"
        baseline_path.write_text(json.dumps(baseline), encoding="utf-8")

        client = StubClient(structured_responses=["not json at all"])
        run = run_cli(
            [
                "--config",
                str(config),
                "--output",
                str(output),
                "--target",
                "bench",
                "--suite",
                "structured_output",
                "--case",
                "structured_output.fast_triage_shape",
                "--baseline",
                str(baseline_path),
            ],
            client=client,
        )

        self.assertEqual(benchmark_cli.EXIT_OK, run.status)
        self.assertEqual("complete", run.events[-1]["event"])

        payload = json.loads((output / RESULTS_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(1, payload["counts"]["failed"])
        self.assertEqual(1, payload["comparison"]["regression_count"])
        self.assertEqual(COMPARISON_NOTE, payload["comparison"]["note"])
        self.assertEqual(VERDICT_FIELDS & set(payload), set())

        report = (output / REPORT_FILENAME).read_text(encoding="utf-8")
        self.assertIn("Regressions", report)
        self.assertIn(NON_BLOCKING_NOTE.split(".")[0], report)

    def test_cases_that_only_exist_on_one_side_are_listed(self) -> None:
        before = self._run(failing=False).result.to_dict()
        after = self._run(failing=False).result.to_dict()
        after["targets"][0]["cases"].append(
            {
                "case_id": "structured_output.extra",
                "suite_id": "structured_output",
                "dimension": "structured_output",
                "status": "passed",
                "reason": "",
            }
        )
        before["targets"][0]["cases"][0]["case_id"] = "structured_output.gone"

        comparison = compare_results(before, after)
        target = comparison["targets"][0]

        self.assertEqual(
            ["structured_output.extra", "structured_output.fast_triage_shape"],
            target["only_in_current"],
        )
        self.assertEqual(["structured_output.gone"], target["only_in_baseline"])
        self.assertEqual(0, comparison["regression_count"])


class TestFailureLocalizationAndRerun(unittest.TestCase):
    """A failure can be located and a single suite can be rerun."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.definition = load_benchmark()

    def test_a_failure_can_be_located(self) -> None:
        case_id = "tool_usage.search_cars_by_camera"
        definition = subset_definition([case_id], self.definition)
        client = StubClient(chat_script=[chat_final("I do not know.")])
        run = run_benchmark(client, definition=definition)
        case = run.result.targets[0].cases[0]

        self.assertIs(CaseStatus.FAILED, case.status)
        self.assertEqual("tool_usage", case.suite_id)
        self.assertEqual(case_id, case.case_id)
        self.assertGreaterEqual(case.duration_ms, 0)

        event = [item for item in run.events if item["event"] == "test_result"][0]
        self.assertEqual("tool_usage", event["suite"])
        self.assertEqual(case_id, event["case"])
        self.assertEqual(case.duration_ms, event["duration_ms"])
        self.assertIn("tool_called", event["failed_checks"])

        failed = [check for check in case.attempts[0].checks if not check.passed]
        self.assertTrue(failed)
        self.assertTrue(all(check.detail for check in failed))

    def test_a_suite_rerun_matches_the_full_run(self) -> None:
        full = run_benchmark(_client(), definition=self.definition)
        rerun = run_benchmark(
            _client(),
            definition=self.definition,
            options=RunOptions(suites=("error_recovery",)),
        )

        expected = [
            case.case_id
            for case in full.result.targets[0].cases
            if case.suite_id == "error_recovery"
        ]
        executed = [
            case.case_id
            for case in rerun.result.targets[0].cases
            if case.status is not CaseStatus.SKIPPED
        ]

        self.assertEqual(expected, executed)
        self.assertEqual(
            [
                case.case_id
                for case in rerun.result.targets[0].cases
                if case.suite_id == "error_recovery"
            ],
            expected,
        )

        for suite in rerun.result.suites:
            if suite["id"] == "error_recovery":
                self.assertTrue(suite["selected"])
            else:
                self.assertFalse(suite["selected"])
                self.assertIn("was not selected", suite["skip_reason"])

    def test_a_case_rerun_matches_the_full_run(self) -> None:
        wanted = (
            "tool_usage.camera_health_window",
            "error_recovery.empty_result_is_not_invented",
        )
        full = run_benchmark(_client(), definition=self.definition)
        rerun = run_benchmark(
            _client(), definition=self.definition, options=RunOptions(cases=wanted)
        )

        expected = [
            case.case_id
            for case in full.result.targets[0].cases
            if case.case_id in wanted
        ]
        executed = [
            case.case_id
            for case in rerun.result.targets[0].cases
            if case.status is not CaseStatus.SKIPPED
        ]

        self.assertEqual(expected, executed)

    def test_a_rerun_writes_fresh_artifacts(self) -> None:
        output = self.directory_out()
        config = self.directory_config()

        for _ in range(2):
            run = run_cli(
                [
                    "--config",
                    str(config),
                    "--output",
                    str(output),
                    "--target",
                    "bench",
                    "--suite",
                    "tool_usage",
                    "--case",
                    "tool_usage.camera_health_window",
                ],
                client=_client(),
            )
            self.assertEqual(benchmark_cli.EXIT_OK, run.status)

        payload = json.loads((output / RESULTS_FILENAME).read_text(encoding="utf-8"))
        executed = [
            case["case_id"]
            for case in payload["targets"][0]["cases"]
            if case["status"] != "skipped"
        ]
        self.assertEqual(["tool_usage.camera_health_window"], executed)
        self.assertTrue((output / REPORT_FILENAME).is_file())

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def directory_out(self) -> Path:
        return self.directory / "out"

    def directory_config(self) -> Path:
        path = self.directory / "config.yml"
        path.write_text(
            "genai:\n  bench:\n    provider: openai\n    model: bench-model-v1\n",
            encoding="utf-8",
        )
        return path


if __name__ == "__main__":
    unittest.main()
