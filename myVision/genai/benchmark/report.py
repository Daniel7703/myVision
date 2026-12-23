"""Self-contained HTML report derived only from a results payload.

The report is a single static file: inline styles, no scripts, no external
resources. Every value is escaped, and the payload is scrubbed again before it
is rendered, so a report regenerated from a results file cannot introduce a
credential. Nothing here decides whether a run is acceptable.
"""

from __future__ import annotations

import html
import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from myVision.genai.benchmark.models import CaseStatus
from myVision.genai.benchmark.redaction import Redactor

logger = logging.getLogger(__name__)

REPORT_FILENAME = "report.html"

STATUS_ORDER: tuple[str, ...] = tuple(status.value for status in CaseStatus)

NON_BLOCKING_NOTE = (
    "This report is a review aid. No pass rate threshold is applied, a lower "
    "pass rate than another model is not a verdict, and a regression is a "
    "finding to review rather than a failed run."
)

MAX_EXCERPT_CHARS = 400
MAX_DETAIL_CHARS = 400

NO_DETAIL_HTML = '<span class="muted">no detail</span>'
NO_TARGETS_HTML = '<p class="muted">No target produced a result.</p>'

_STYLE = """
:root { color-scheme: light dark; }
body {
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  margin: 0 auto;
  max-width: 76rem;
  padding: 1.5rem;
  line-height: 1.5;
}
h1 { font-size: 1.6rem; margin-bottom: 0.25rem; }
h2 { font-size: 1.2rem; margin-top: 2rem; }
h3 { font-size: 1rem; margin-top: 1.5rem; }
p.note { background: #f4f4f5; border-left: 4px solid #71717a; padding: 0.75rem 1rem; }
table { border-collapse: collapse; width: 100%; margin-top: 0.75rem; font-size: 0.9rem; }
th, td { border: 1px solid #d4d4d8; padding: 0.4rem 0.6rem; text-align: left; vertical-align: top; }
th { background: #f4f4f5; }
dl.facts { display: grid; grid-template-columns: max-content 1fr; gap: 0.25rem 1rem; }
dl.facts dt { font-weight: 600; }
dl.facts dd { margin: 0; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.85em; }
.status { font-weight: 600; }
.status-passed { color: #15803d; }
.status-failed { color: #b91c1c; }
.status-skipped { color: #52525b; }
.status-unavailable { color: #a16207; }
.status-timeout { color: #9a3412; }
.status-error { color: #7f1d1d; }
.regression { color: #b91c1c; font-weight: 600; }
.improvement { color: #15803d; font-weight: 600; }
.muted { color: #52525b; }
@media (prefers-color-scheme: dark) {
  body { background: #18181b; color: #e4e4e7; }
  th { background: #27272a; }
  th, td { border-color: #3f3f46; }
  p.note { background: #27272a; }
  .muted { color: #a1a1aa; }
}
"""


def _escape(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}..."


def _counts_text(counts: Mapping[str, Any]) -> str:
    parts = [
        f"{status} {_escape(counts.get(status, 0))}"
        for status in STATUS_ORDER
        if counts.get(status)
    ]
    return ", ".join(parts) if parts else "no cases"


def _status_cell(status: Any) -> str:
    value = str(status or "unknown")
    return f'<span class="status status-{_escape(value)}">{_escape(value)}</span>'


def _facts(rows: Sequence[tuple[str, Any]]) -> str:
    items = "".join(
        f"<dt>{_escape(label)}</dt><dd>{_escape(value)}</dd>" for label, value in rows
    )
    return f'<dl class="facts">{items}</dl>'


def _run_section(payload: Mapping[str, Any]) -> str:
    environment = _mapping(payload.get("environment"))
    rows: list[tuple[str, Any]] = [
        ("Benchmark version", payload.get("benchmark_version")),
        ("Cases digest", payload.get("cases_digest")),
        ("Tool registry digest", payload.get("tool_registry_digest")),
        ("Mode", payload.get("mode")),
        ("Repeats per case", payload.get("repeats")),
        ("Per attempt timeout (s)", payload.get("timeout_seconds")),
        ("Started", payload.get("started_at")),
        ("Finished", payload.get("finished_at")),
        ("Duration (ms)", payload.get("duration_ms")),
        ("Python", environment.get("python")),
        ("Platform", environment.get("platform")),
        ("Results schema", payload.get("schema")),
    ]
    return _facts(rows)


def _prompt_sources(payload: Mapping[str, Any]) -> str:
    sources = _mapping(payload.get("prompt_sources"))
    if not sources:
        return ""

    rows = "".join(
        f"<tr><td><code>{_escape(kind)}</code></td>"
        f"<td><code>{_escape(source)}</code></td></tr>"
        for kind, source in sorted(sources.items())
    )
    return (
        "<h3>Prompt sources</h3>"
        "<table><thead><tr><th>Case kind</th><th>Production builder</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


def _target_label(target: Mapping[str, Any]) -> str:
    return str(target.get("target_id") or "unknown target")


def _comparison_matrix(payload: Mapping[str, Any]) -> str:
    targets = [_mapping(item) for item in _sequence(payload.get("targets"))]
    if not targets:
        return '<p class="muted">No target produced a result.</p>'

    suites = [_mapping(item) for item in _sequence(payload.get("suites"))]
    header = "".join(f"<th>{_escape(_target_label(target))}</th>" for target in targets)
    rows: list[str] = []

    for suite in suites:
        case_ids = {str(case_id) for case_id in _sequence(suite.get("case_ids"))}
        cells: list[str] = []

        for target in targets:
            cases = [
                _mapping(case)
                for case in _sequence(target.get("cases"))
                if str(case.get("case_id")) in case_ids
            ]
            if not cases:
                cells.append('<td class="muted">not run</td>')
                continue

            counts = {status: 0 for status in STATUS_ORDER}
            for case in cases:
                status = str(case.get("status"))
                if status in counts:
                    counts[status] += 1
            executed = sum(
                counts[status]
                for status in ("passed", "failed", "timeout", "error", "unavailable")
            )
            cells.append(
                f"<td>{_escape(counts['passed'])}/{_escape(executed)} passed"
                f'<br><span class="muted">{_counts_text(counts)}</span></td>'
            )

        rows.append(
            f"<tr><th>{_escape(suite.get('id'))}"
            f'<br><span class="muted">{_escape(suite.get("dimension"))}</span></th>'
            + "".join(cells)
            + "</tr>"
        )

    totals: list[str] = []
    for target in targets:
        totals.append(f"<td>{_counts_text(_mapping(target.get('counts')))}</td>")

    rows.append(f"<tr><th>All suites</th>{''.join(totals)}</tr>")

    return (
        "<table><thead><tr><th>Suite</th>"
        f"{header}</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _failed_checks(case: Mapping[str, Any]) -> str:
    lines: list[str] = []

    for attempt in _sequence(case.get("attempts")):
        entry = _mapping(attempt)
        for check in _sequence(entry.get("checks")):
            item = _mapping(check)
            if item.get("passed"):
                continue
            lines.append(
                f"<li>attempt {_escape(entry.get('index'))}: "
                f"<code>{_escape(item.get('type'))}</code> "
                f"{_escape(_truncate(str(item.get('detail', '')), MAX_DETAIL_CHARS))}</li>"
            )

    return f"<ul>{''.join(lines)}</ul>" if lines else ""


def _tool_calls(case: Mapping[str, Any]) -> str:
    lines: list[str] = []

    for attempt in _sequence(case.get("attempts")):
        entry = _mapping(attempt)
        for call in _sequence(entry.get("tool_calls")):
            item = _mapping(call)
            arguments = json.dumps(
                _mapping(item.get("arguments")), sort_keys=True, default=str
            )
            lines.append(
                f"<li>attempt {_escape(entry.get('index'))}, turn "
                f"{_escape(item.get('turn'))}: <code>{_escape(item.get('name'))}</code> "
                f"{_escape(_truncate(arguments, MAX_DETAIL_CHARS))}</li>"
            )

    return f"<ul>{''.join(lines)}</ul>" if lines else ""


def _case_rows(target: Mapping[str, Any]) -> str:
    rows: list[str] = []

    for raw_case in _sequence(target.get("cases")):
        case = _mapping(raw_case)
        excerpt = ""
        for attempt in _sequence(case.get("attempts")):
            text = _mapping(attempt).get("response_excerpt")
            if text:
                excerpt = _truncate(str(text), MAX_EXCERPT_CHARS)

        detail = "".join(
            part
            for part in (
                _failed_checks(case),
                _tool_calls(case),
                f'<p class="muted">{_escape(excerpt)}</p>' if excerpt else "",
            )
            if part
        )

        rows.append(
            "<tr>"
            f"<td><code>{_escape(case.get('case_id'))}</code></td>"
            f"<td>{_escape(case.get('suite_id'))}</td>"
            f"<td>{_escape(case.get('dimension'))}</td>"
            f"<td>{_escape(case.get('behavior'))}</td>"
            f"<td>{_status_cell(case.get('status'))}</td>"
            f"<td>{_escape(case.get('duration_ms'))}</td>"
            f"<td>{_escape(case.get('reason'))}</td>"
            f"<td>{_escape(len(_sequence(case.get('attempts'))))}</td>"
            f"<td>{_escape(case.get('self_score'))}</td>"
            f"<td>{detail or NO_DETAIL_HTML}</td>"
            "</tr>"
        )

    return "".join(rows)


def _target_section(target: Mapping[str, Any]) -> str:
    capabilities = _mapping(target.get("capabilities"))
    facts = _facts(
        [
            ("Provider", target.get("provider")),
            ("Model", target.get("model")),
            ("Endpoint", target.get("endpoint") or "not recorded"),
            ("Vision supported", capabilities.get("vision_supported")),
            ("Vision source", capabilities.get("vision_source")),
            ("Model listed", capabilities.get("model_listed")),
            ("Models served", capabilities.get("model_count")),
            ("Probe error", capabilities.get("probe_error") or "none"),
            ("Unavailable reason", target.get("unavailable_reason") or "none"),
        ]
    )

    return (
        f"<h3>{_escape(_target_label(target))}</h3>"
        f"{facts}"
        "<table><thead><tr>"
        "<th>Case</th><th>Suite</th><th>Dimension</th><th>Behavior</th>"
        "<th>Status</th><th>Duration (ms)</th><th>Reason</th><th>Attempts</th>"
        "<th>Self score (reference only)</th><th>Detail</th>"
        "</tr></thead>"
        f"<tbody>{_case_rows(target)}</tbody></table>"
    )


def _finding_rows(findings: Sequence[Any], css_class: str) -> str:
    rows = []

    for raw in findings:
        finding = _mapping(raw)
        rows.append(
            "<tr>"
            f"<td><code>{_escape(finding.get('case_id'))}</code></td>"
            f"<td>{_escape(finding.get('suite_id'))}</td>"
            f"<td>{_escape(finding.get('dimension'))}</td>"
            f"<td>{_status_cell(finding.get('before'))} to "
            f"{_status_cell(finding.get('after'))}</td>"
            f"<td>{_escape(finding.get('before_reason'))}</td>"
            f"<td>{_escape(finding.get('after_reason'))}</td>"
            f'<td class="{css_class}">{css_class}</td>'
            "</tr>"
        )

    return "".join(rows)


def _comparison_section(payload: Mapping[str, Any]) -> str:
    comparison = _mapping(payload.get("comparison"))
    if not comparison:
        return ""

    header = (
        "<table><thead><tr><th>Case</th><th>Suite</th><th>Dimension</th>"
        "<th>Status change</th><th>Before reason</th><th>After reason</th>"
        "<th>Finding</th></tr></thead>"
    )
    parts: list[str] = [
        "<h2>Baseline comparison</h2>",
        f'<p class="note">{_escape(comparison.get("note"))}</p>',
        _facts(
            [
                (
                    "Baseline benchmark version",
                    comparison.get("baseline_benchmark_version"),
                ),
                ("Baseline cases digest", comparison.get("baseline_cases_digest")),
                ("Benchmark version", comparison.get("benchmark_version")),
                ("Cases digest", comparison.get("cases_digest")),
                ("Version match", comparison.get("version_match")),
                ("Digest match", comparison.get("digest_match")),
                ("Regression findings", comparison.get("regression_count")),
                (
                    "Targets only in baseline",
                    ", ".join(_sequence(comparison.get("targets_only_in_baseline")))
                    or "none",
                ),
                (
                    "Targets only in this run",
                    ", ".join(_sequence(comparison.get("targets_only_in_current")))
                    or "none",
                ),
            ]
        ),
    ]

    for raw_target in _sequence(comparison.get("targets")):
        target = _mapping(raw_target)
        parts.append(f"<h3>{_escape(target.get('target_id'))}</h3>")
        parts.append(
            _facts(
                [
                    ("Compared cases", target.get("compared")),
                    ("Unchanged", target.get("unchanged")),
                    ("Regressions", len(_sequence(target.get("regressions")))),
                    ("Improvements", len(_sequence(target.get("improvements")))),
                    (
                        "Only in baseline",
                        ", ".join(_sequence(target.get("only_in_baseline"))) or "none",
                    ),
                    (
                        "Only in this run",
                        ", ".join(_sequence(target.get("only_in_current"))) or "none",
                    ),
                ]
            )
        )

        regressions = _sequence(target.get("regressions"))
        if regressions:
            parts.append(
                "<h4>Regressions to review</h4>"
                f"{header}<tbody>{_finding_rows(regressions, 'regression')}</tbody></table>"
            )

        improvements = _sequence(target.get("improvements"))
        if improvements:
            parts.append(
                "<h4>Improvements</h4>"
                f"{header}<tbody>{_finding_rows(improvements, 'improvement')}</tbody></table>"
            )

    return "".join(parts)


def render_report(payload: Mapping[str, Any], redactor: Redactor | None = None) -> str:
    """Return the self-contained HTML report of one results payload.

    Args:
        payload: A results payload, as written by the runner or loaded from a
            results file.
        redactor: Scrubber applied before rendering. A fresh one is used when
            omitted, which still removes authorization patterns.

    Returns:
        The complete HTML document.
    """
    scrubber = redactor or Redactor()
    data = _mapping(scrubber.value(dict(payload)))

    unavailable = data.get("unavailable_reason")
    unavailable_html = (
        f'<p class="note">No target could run: {_escape(unavailable)}</p>'
        if unavailable
        else ""
    )
    targets = "".join(
        _target_section(_mapping(target)) for target in _sequence(data.get("targets"))
    )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>GenAI behavior benchmark report</title>\n"
        f"<style>{_STYLE}</style>\n</head>\n<body>\n"
        "<h1>GenAI behavior benchmark report</h1>\n"
        f'<p class="note">{_escape(NON_BLOCKING_NOTE)}</p>\n'
        f"{unavailable_html}"
        "<h2>Run</h2>\n"
        f"{_run_section(data)}"
        f"{_prompt_sources(data)}"
        "<h2>Cross-model comparison</h2>\n"
        f"{_comparison_matrix(data)}"
        f"{_comparison_section(data)}"
        "<h2>Targets and cases</h2>\n"
        f"{targets or NO_TARGETS_HTML}"
        "\n</body>\n</html>\n"
    )


def write_report(
    directory: Path, payload: Mapping[str, Any], redactor: Redactor | None = None
) -> Path:
    """Write the HTML report of ``payload`` into ``directory``.

    Args:
        directory: Output directory, already validated.
        payload: The results payload.
        redactor: Scrubber applied before rendering.

    Returns:
        The path of the written file.
    """
    path = directory / REPORT_FILENAME
    path.write_text(render_report(payload, redactor), encoding="utf-8")
    return path
