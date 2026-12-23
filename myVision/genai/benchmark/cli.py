"""Command line entry point of the GenAI behavior benchmark.

The runner is an operations tool: it is started as its own process, it reads
only the ``genai`` section of an explicitly given configuration file, and it
writes its artifacts to a directory outside the repository worktree. It adds no
HTTP endpoint, no interface entry and no scheduled job.

Exit status is 0 whenever a result was produced, including a run whose cases
failed and a run where no provider is configured. It is non-zero only when no
result could be produced at all.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from myVision.genai.benchmark.config import (
    ConfigError,
    LoadedConfig,
    TargetSelectionError,
    TargetSpec,
    build_client,
    load_genai_config,
    select_targets,
)
from myVision.genai.benchmark.events import (
    HUMAN_PREFIX,
    EventStream,
    install_log_redaction,
)
from myVision.genai.benchmark.models import RunMode, RunResult
from myVision.genai.benchmark.redaction import Redactor
from myVision.genai.benchmark.report import write_report
from myVision.genai.benchmark.results import (
    OutputError,
    ResultsError,
    ensure_output_dir,
    is_inside_repo,
    load_results,
    repo_root,
    write_results,
)
from myVision.genai.benchmark.runner import (
    DEFAULT_TIMEOUT_SECONDS,
    BenchmarkRunner,
    RunOptions,
)
from myVision.genai.benchmark.suites import SuiteError, load_benchmark, unknown_ids

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_ERROR = 2

MAX_REPEATS = 20
MAX_TIMEOUT_SECONDS = 3600.0

HELP_FLAGS = frozenset({"-h", "--help"})

DESCRIPTION = """\
Run the offline GenAI and vision model behavior benchmark against the providers
that are already configured in an explicit Frigate configuration file.
"""

EPILOG = """\
Notes:
  The configuration path is always explicit. The runner never reads
  config/config.yml and never reads FRIGATE_CONFIG_FILE, and it parses only the
  genai section of the file it is given.

  Progress events are written to standard output, one JSON object per line:
  ready, suite_start, test_result, suite_end and complete. Every human readable
  line, including this usage text, goes to standard error.

  A target names a configured provider entry, optionally with the model that
  entry configures, for example --target descriptions or --target chat:gpt-4o.
  A target that is not configured is rejected before any request is made.

  The output directory must be outside the repository worktree.

  Exit status is 0 whenever a result was produced, including failed cases and a
  run without a usable provider. It is 2 when no result could be produced.

Examples:
  python -m myVision.genai.benchmark --config /config/config.yml \\
      --target descriptions --output /tmp/benchmark
  python -m myVision.genai.benchmark --config /config/config.yml \\
      --target chat --mode llm --suite tool_usage --output /tmp/benchmark
  python -m myVision.genai.benchmark --report-only /tmp/benchmark/results.json \\
      --output /tmp/benchmark
"""


class _Parser(argparse.ArgumentParser):
    """An argument parser whose messages go to the captured error stream."""

    def __init__(self, *args: Any, err: TextIO, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._err = err

    def _print_message(self, message: str | None, file: Any = None) -> None:
        if message:
            self._err.write(message)


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"{value!r} is not an integer") from err

    if not 1 <= parsed <= MAX_REPEATS:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_REPEATS}")

    return parsed


def _positive_seconds(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number") from err

    if not 0 < parsed <= MAX_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError(
            f"must be greater than 0 and at most {MAX_TIMEOUT_SECONDS:g}"
        )

    return parsed


def build_parser(err: TextIO) -> argparse.ArgumentParser:
    """Return the argument parser of the benchmark runner."""
    parser = _Parser(
        prog="python -m myVision.genai.benchmark",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        err=err,
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help=(
            "explicit Frigate configuration file to read the genai section from; "
            "required for a run"
        ),
    )
    parser.add_argument(
        "--output",
        metavar="DIR",
        required=True,
        help=(
            "directory that receives results.json and report.html; it must be "
            "outside the repository worktree"
        ),
    )
    parser.add_argument(
        "--target",
        metavar="ENTRY[:MODEL]",
        action="append",
        default=[],
        help=(
            "configured provider entry to run, optionally with the model that "
            "entry configures; repeat for several targets"
        ),
    )
    parser.add_argument(
        "--mode",
        choices=[mode.value for mode in RunMode],
        default=RunMode.FULL.value,
        help="which suite families to run (default: full)",
    )
    parser.add_argument(
        "--repeat",
        metavar="N",
        type=_positive_int,
        default=1,
        help=(
            f"explicit attempts per case, between 1 and {MAX_REPEATS}; every "
            "attempt is recorded and nothing is retried implicitly (default: 1)"
        ),
    )
    parser.add_argument(
        "--timeout",
        metavar="SECONDS",
        type=_positive_seconds,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"per attempt bound in seconds (default: {DEFAULT_TIMEOUT_SECONDS:g})",
    )
    parser.add_argument(
        "--suite",
        metavar="ID",
        action="append",
        default=[],
        help="run only this suite; repeat for several suites",
    )
    parser.add_argument(
        "--case",
        metavar="ID",
        action="append",
        default=[],
        help="run only this case; repeat for several cases",
    )
    parser.add_argument(
        "--baseline",
        metavar="RESULTS_JSON",
        help="results file of an earlier run to compare against",
    )
    parser.add_argument(
        "--report-only",
        metavar="RESULTS_JSON",
        help="regenerate the report from an existing results file without running",
    )
    return parser


def _human(err: TextIO, message: str) -> None:
    err.write(f"{HUMAN_PREFIX} {message}\n")
    err.flush()


def _fail(err: TextIO, message: str) -> int:
    _human(err, message)
    return EXIT_ERROR


def _configure_logging(err: TextIO) -> None:
    """Send library log records to standard error, never to standard output."""
    logging.basicConfig(
        stream=err,
        level=logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )


def _redactor_for(loaded: LoadedConfig) -> Redactor:
    """Return a scrubber holding every credential the configuration resolves."""
    redactor = Redactor()

    for entry in loaded.entries.values():
        redactor.add(getattr(entry.config, "api_key", None))

    return redactor


def _select(
    loaded: LoadedConfig, requested: Sequence[str], err: TextIO
) -> tuple[list[TargetSpec], str | None, int | None]:
    """Resolve the requested targets.

    Returns:
        The selected targets, the reason no target can run, and an exit status
        when the selection itself is invalid.
    """
    if not loaded.usable:
        reason = loaded.unavailable_reason() or "no usable GenAI provider is configured"
        if requested:
            reason = f"{reason}; requested target(s) {', '.join(requested)} could not be resolved"
        return [], reason, None

    if not requested:
        known = ", ".join(sorted(loaded.entries))
        return (
            [],
            None,
            _fail(
                err,
                f"--target is required because {loaded.path} configures GenAI "
                f"provider entries ({known})",
            ),
        )

    try:
        return select_targets(loaded, requested), None, None
    except TargetSelectionError as selection_err:
        return [], None, _fail(err, str(selection_err))


def _run(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    output_path = Path(args.output).expanduser()

    if is_inside_repo(output_path):
        return _fail(
            err,
            "refusing to write benchmark artifacts inside the repository worktree: "
            f"{output_path} (choose a directory outside {repo_root()})",
        )

    try:
        definition = load_benchmark()
    except SuiteError as suite_err:
        return _fail(err, f"the benchmark data could not be loaded: {suite_err}")

    unknown_suites = unknown_ids(args.suite, [suite.id for suite in definition.suites])
    if unknown_suites:
        return _fail(
            err,
            f"unknown suite(s): {', '.join(unknown_suites)} "
            f"(known suites: {', '.join(suite.id for suite in definition.suites)})",
        )

    unknown_cases = unknown_ids(args.case, [case.id for case in definition.cases])
    if unknown_cases:
        return _fail(err, f"unknown case(s): {', '.join(unknown_cases)}")

    try:
        loaded = load_genai_config(args.config)
    except ConfigError as config_err:
        return _fail(err, str(config_err))

    targets, unavailable_reason, status = _select(loaded, args.target, err)
    if status is not None:
        return status

    baseline: Mapping[str, Any] | None = None
    if args.baseline:
        try:
            baseline = load_results(args.baseline)
        except ResultsError as results_err:
            return _fail(err, str(results_err))

    try:
        output_dir = ensure_output_dir(args.output)
    except OutputError as output_err:
        return _fail(err, str(output_err))

    redactor = _redactor_for(loaded)
    install_log_redaction(redactor)

    def client_factory(spec: TargetSpec) -> Any:
        return build_client(loaded.entries[spec.entry], args.timeout)

    def finalize(result: RunResult) -> Mapping[str, Any]:
        payload = result.to_dict()
        results_path = write_results(output_dir, payload, redactor)
        report_path = write_report(output_dir, payload, redactor)
        return {
            "results_path": str(results_path),
            "report_path": str(report_path),
        }

    options = RunOptions(
        mode=RunMode(args.mode),
        repeats=args.repeat,
        timeout_seconds=args.timeout,
        suites=tuple(args.suite),
        cases=tuple(args.case),
    )
    runner = BenchmarkRunner(
        definition,
        options,
        EventStream(out, err, redactor),
        redactor=redactor,
        client_factory=client_factory,
        finalize=finalize,
    )
    runner.run(targets, unavailable_reason=unavailable_reason, baseline=baseline)
    return EXIT_OK


def _report_only(args: argparse.Namespace, err: TextIO) -> int:
    if args.config or args.target or args.baseline:
        _human(err, "--report-only ignores the run options that were also given")

    try:
        payload = load_results(args.report_only)
    except ResultsError as results_err:
        return _fail(err, str(results_err))

    try:
        output_dir = ensure_output_dir(args.output)
    except OutputError as output_err:
        return _fail(err, str(output_err))

    report_path = write_report(output_dir, payload, Redactor())
    _human(err, f"report written to {report_path}")
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run the benchmark command line.

    Args:
        argv: Arguments without the program name. Defaults to ``sys.argv``.
        stdout: Stream that receives the progress events.
        stderr: Stream that receives every human readable line.

    Returns:
        0 when a result was produced, 2 when no result could be produced.
    """
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser(err)

    if HELP_FLAGS & set(arguments):
        err.write(parser.format_help())
        err.flush()
        return EXIT_OK

    _configure_logging(err)

    try:
        args = parser.parse_args(arguments)
    except SystemExit as exit_error:
        return int(exit_error.code or EXIT_ERROR)

    if args.report_only:
        return _report_only(args, err)

    if not args.config:
        return _fail(
            err,
            "--config is required: the benchmark only reads the genai section of "
            "an explicitly given configuration file",
        )

    return _run(args, out, err)
