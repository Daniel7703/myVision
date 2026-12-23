"""Machine readable results: output location, loading and baseline comparison.

Artifacts never go inside the repository worktree, a results file is plain JSON
with a fixed schema identifier, and a comparison against a baseline only lists
what changed. It never applies a pass rate threshold and never judges a run.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from myVision.genai.benchmark.models import (
    RESULTS_SCHEMA,
    STATUS_RANK,
    CaseStatus,
    RunResult,
)
from myVision.genai.benchmark.redaction import Redactor

logger = logging.getLogger(__name__)

RESULTS_FILENAME = "results.json"
REPORT_FILENAME = "report.html"

COMPARISON_NOTE = (
    "Regressions are findings to review. No pass rate threshold is applied and "
    "the run is never judged as failed or unqualified."
)

MAX_LISTED_CASES = 200


class OutputError(Exception):
    """The requested output location may not be used."""


class ResultsError(Exception):
    """A results file could not be read or is not a benchmark result."""


def repo_root() -> Path:
    """Return the repository root that must never receive artifacts.

    The root is the closest ancestor of this package that holds a ``.git``
    entry. When the package is installed without one, the layout of the source
    tree is assumed.
    """
    package_dir = Path(__file__).resolve().parent

    for candidate in package_dir.parents:
        if (candidate / ".git").exists():
            return candidate

    return package_dir.parents[2]


def is_inside_repo(path: Path) -> bool:
    """Return whether ``path`` is the repository root or inside it."""
    root = repo_root()
    resolved = Path(path).expanduser().resolve()

    return resolved == root or root in resolved.parents


def ensure_output_dir(path: str | Path) -> Path:
    """Create and return the output directory, refusing the repository tree.

    Args:
        path: Directory that receives the results and the report.

    Returns:
        The resolved directory.

    Raises:
        OutputError: The directory is inside the repository worktree, or it
            cannot be created.
    """
    resolved = Path(path).expanduser().resolve()

    if is_inside_repo(resolved):
        raise OutputError(
            f"refusing to write benchmark artifacts inside the repository worktree: "
            f"{resolved} (choose a directory outside {repo_root()})"
        )

    try:
        resolved.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise OutputError(
            f"unable to create the output directory {resolved}: {err.strerror}"
        ) from err

    if not resolved.is_dir():
        raise OutputError(f"the output path is not a directory: {resolved}")

    return resolved


def results_payload(result: RunResult) -> dict[str, Any]:
    """Return the JSON payload of a run result."""
    return result.to_dict()


def write_results(
    directory: Path, payload: Mapping[str, Any], redactor: Redactor
) -> Path:
    """Write the results file, scrubbing every known credential first.

    Args:
        directory: Output directory, already validated.
        payload: The run result payload.
        redactor: Scrubber holding the configured credential values.

    Returns:
        The path of the written file.
    """
    path = directory / RESULTS_FILENAME
    text = json.dumps(redactor.value(dict(payload)), indent=2, ensure_ascii=False)
    path.write_text(f"{text}\n", encoding="utf-8")
    return path


def load_results(path: str | Path) -> dict[str, Any]:
    """Load a results file written by this benchmark.

    Args:
        path: The results file.

    Returns:
        The parsed payload.

    Raises:
        ResultsError: The file is unreadable, is not JSON, or is not a
            benchmark results file.
    """
    source = Path(path).expanduser()

    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError as err:
        raise ResultsError(f"results file not found: {source}") from err
    except UnicodeDecodeError as err:
        raise ResultsError(f"{source} is not UTF-8 text") from err
    except json.JSONDecodeError as err:
        raise ResultsError(f"{source} is not valid JSON: {err}") from err
    except OSError as err:
        raise ResultsError(f"unable to read {source}: {err.strerror}") from err

    if not isinstance(raw, dict):
        raise ResultsError(f"{source} does not hold a results object")

    if raw.get("schema") != RESULTS_SCHEMA:
        raise ResultsError(
            f"{source} is not a benchmark results file (expected schema {RESULTS_SCHEMA})"
        )

    return raw


def _case_index(payload: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    index: dict[tuple[str, str], Mapping[str, Any]] = {}

    for target in payload.get("targets") or []:
        if not isinstance(target, Mapping):
            continue

        target_id = str(target.get("target_id", ""))
        for case in target.get("cases") or []:
            if not isinstance(case, Mapping):
                continue
            index[(target_id, str(case.get("case_id", "")))] = case

    return index


def _status_of(case: Mapping[str, Any]) -> CaseStatus | None:
    raw = case.get("status")

    try:
        return CaseStatus(str(raw))
    except ValueError:
        return None


def _finding(
    case_id: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "suite_id": str(after.get("suite_id", "")),
        "dimension": str(after.get("dimension", "")),
        "before": str(before.get("status", "")),
        "after": str(after.get("status", "")),
        "before_reason": str(before.get("reason", "")),
        "after_reason": str(after.get("reason", "")),
    }


def compare_results(
    baseline: Mapping[str, Any], current: Mapping[str, Any]
) -> dict[str, Any]:
    """Compare two runs case by case and list what needs review.

    Cases are paired by target identifier and stable case identifier. A case
    whose status got worse is a regression finding; a case whose status got
    better is listed as an improvement. Nothing here decides whether a run is
    acceptable: no threshold is applied and no verdict is produced.

    Args:
        baseline: Results of the earlier run.
        current: Results of the run being reported.

    Returns:
        The comparison, ready to be stored in the results file.
    """
    before_index = _case_index(baseline)
    after_index = _case_index(current)

    baseline_targets = {
        str(target.get("target_id", ""))
        for target in baseline.get("targets") or []
        if isinstance(target, Mapping)
    }
    current_targets = {
        str(target.get("target_id", ""))
        for target in current.get("targets") or []
        if isinstance(target, Mapping)
    }

    targets: list[dict[str, Any]] = []
    regression_count = 0

    for target_id in sorted(current_targets & baseline_targets):
        regressions: list[dict[str, Any]] = []
        improvements: list[dict[str, Any]] = []
        unchanged = 0
        only_in_baseline: list[str] = []
        only_in_current: list[str] = []

        case_ids = sorted(
            {
                case_id
                for (owner, case_id) in set(before_index) | set(after_index)
                if owner == target_id
            }
        )

        for case_id in case_ids:
            before = before_index.get((target_id, case_id))
            after = after_index.get((target_id, case_id))

            if before is None:
                only_in_current.append(case_id)
                continue

            if after is None:
                only_in_baseline.append(case_id)
                continue

            before_status = _status_of(before)
            after_status = _status_of(after)

            if before_status is None or after_status is None:
                unchanged += 1
                continue

            if STATUS_RANK[after_status] > STATUS_RANK[before_status]:
                regressions.append(_finding(case_id, before, after))
            elif STATUS_RANK[after_status] < STATUS_RANK[before_status]:
                improvements.append(_finding(case_id, before, after))
            else:
                unchanged += 1

        regression_count += len(regressions)
        targets.append(
            {
                "target_id": target_id,
                "compared": len(case_ids)
                - len(only_in_baseline)
                - len(only_in_current),
                "unchanged": unchanged,
                "regressions": regressions[:MAX_LISTED_CASES],
                "improvements": improvements[:MAX_LISTED_CASES],
                "only_in_baseline": only_in_baseline[:MAX_LISTED_CASES],
                "only_in_current": only_in_current[:MAX_LISTED_CASES],
            }
        )

    return {
        "baseline_benchmark_version": str(baseline.get("benchmark_version", "")),
        "baseline_cases_digest": str(baseline.get("cases_digest", "")),
        "benchmark_version": str(current.get("benchmark_version", "")),
        "cases_digest": str(current.get("cases_digest", "")),
        "version_match": baseline.get("benchmark_version")
        == current.get("benchmark_version"),
        "digest_match": baseline.get("cases_digest") == current.get("cases_digest"),
        "targets_only_in_baseline": sorted(baseline_targets - current_targets),
        "targets_only_in_current": sorted(current_targets - baseline_targets),
        "regression_count": regression_count,
        "targets": targets,
        "note": COMPARISON_NOTE,
    }
