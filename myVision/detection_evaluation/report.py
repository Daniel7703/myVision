"""Deterministic JSON reports and Markdown summaries."""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from myVision.detection_evaluation.metrics import EvaluationResult

SCHEMA_VERSION = "1.0"
FLOAT_DECIMALS = 6
MARKDOWN_FLOAT_DECIMALS = 4
REPORT_JSON_FILENAME = "report.json"
REPORT_MARKDOWN_FILENAME = "report.md"


def _report_float(value: float) -> float:
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError("report values must be finite")
    rounded = round(numeric, FLOAT_DECIMALS)
    if rounded == 0.0:
        return 0.0
    return rounded


def build_report(result: EvaluationResult) -> dict[str, Any]:
    """Build a JSON-serializable report from an evaluation result."""
    confusion = result.confusion_matrix
    average_precision = result.average_precision

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "parameters": {
            "confidence_threshold": _report_float(result.confidence_threshold),
            "iou_threshold": _report_float(result.iou_threshold),
            "max_detections_per_image_per_class": 100,
            "recall_interpolation_points": 101,
        },
        "classes": list(result.classes),
        "counts": {
            "ground_truths": result.counts.ground_truths,
            "predictions_total": result.counts.predictions_total,
            "predictions_evaluated": result.counts.predictions_evaluated,
            "predictions_below_threshold": (
                result.counts.predictions_total - result.counts.predictions_evaluated
            ),
            "true_positives": result.counts.true_positives,
            "false_positives": result.counts.false_positives,
            "false_negatives": result.counts.false_negatives,
            "confusions": result.counts.confusions,
        },
        "overall": {
            "micro": {
                "precision": _report_float(result.micro.precision),
                "recall": _report_float(result.micro.recall),
                "f1": _report_float(result.micro.f1),
                "true_positives": result.micro.true_positives,
                "false_positives": result.micro.false_positives,
                "false_negatives": result.micro.false_negatives,
            },
            "macro": {
                "precision": _report_float(result.macro.precision),
                "recall": _report_float(result.macro.recall),
                "f1": _report_float(result.macro.f1),
                "classes": list(result.macro.classes),
            },
        },
        "per_class": [
            {
                "label": metric.label,
                "true_positives": metric.true_positives,
                "false_positives": metric.false_positives,
                "false_negatives": metric.false_negatives,
                "precision": _report_float(metric.precision),
                "recall": _report_float(metric.recall),
                "f1": _report_float(metric.f1),
            }
            for metric in result.per_class
        ],
        "confusion_matrix": {
            "row_labels": list(confusion.row_labels),
            "column_labels": list(confusion.column_labels),
            "matrix": [list(row) for row in confusion.matrix],
        },
        "map": {
            "map_50": _report_float(average_precision.map_50),
            "map_75": _report_float(average_precision.map_75),
            "map_50_95": _report_float(average_precision.map_50_95),
            "per_class": [
                {
                    "label": item.label,
                    "ground_truths": item.ground_truths,
                    "ap_50": _report_float(item.ap_50),
                    "ap_75": _report_float(item.ap_75),
                    "ap_50_95": _report_float(item.ap_50_95),
                }
                for item in average_precision.per_class
            ],
        },
        "size_buckets": {
            bucket.name: {
                "ground_truths": bucket.ground_truths,
                "true_positives": bucket.true_positives,
                "false_negatives": bucket.false_negatives,
                "false_positives": bucket.false_positives,
                "recall": _report_float(bucket.recall),
            }
            for bucket in result.size_buckets
        },
    }
    return report


def _markdown_float(value: Any) -> str:
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError("markdown report values must be finite")
    return f"{numeric:.{MARKDOWN_FLOAT_DECIMALS}f}"


def _escape_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _markdown_table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(_escape_cell(header) for header in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_escape_cell(cell) for cell in row) + " |")
    return lines


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render a Markdown summary from a built report dictionary."""
    parameters = report["parameters"]
    counts = report["counts"]
    overall = report["overall"]
    map_report = report["map"]
    confusion = report["confusion_matrix"]
    size_buckets = report["size_buckets"]

    lines: list[str] = ["# Detection Evaluation Report", ""]

    lines.append("## Parameters")
    lines.append("")
    lines.extend(
        _markdown_table(
            ["Parameter", "Value"],
            [
                [
                    "Confidence threshold",
                    _markdown_float(parameters["confidence_threshold"]),
                ],
                [
                    "IoU threshold",
                    _markdown_float(parameters["iou_threshold"]),
                ],
            ],
        )
    )
    lines.append("")

    classes = report["classes"]
    lines.append("## Classes")
    lines.append("")
    lines.append(
        "Declared classes in deterministic order: "
        + (", ".join(f"`{_escape_cell(label)}`" for label in classes) or "(none)")
    )
    lines.append("")

    lines.append("## Failure Statistics")
    lines.append("")
    lines.extend(
        _markdown_table(
            ["Metric", "Count"],
            [
                ["Ground truths", counts["ground_truths"]],
                ["Predictions total", counts["predictions_total"]],
                [
                    "Predictions evaluated",
                    counts["predictions_evaluated"],
                ],
                [
                    "Predictions below threshold",
                    counts["predictions_below_threshold"],
                ],
                ["True positives", counts["true_positives"]],
                ["False positives", counts["false_positives"]],
                ["False negatives", counts["false_negatives"]],
                ["Class confusions", counts["confusions"]],
            ],
        )
    )
    lines.append("")

    lines.append("## Overall Metrics")
    lines.append("")
    lines.extend(
        _markdown_table(
            ["Average", "Precision", "Recall", "F1"],
            [
                [
                    "Micro",
                    _markdown_float(overall["micro"]["precision"]),
                    _markdown_float(overall["micro"]["recall"]),
                    _markdown_float(overall["micro"]["f1"]),
                ],
                [
                    "Macro",
                    _markdown_float(overall["macro"]["precision"]),
                    _markdown_float(overall["macro"]["recall"]),
                    _markdown_float(overall["macro"]["f1"]),
                ],
            ],
        )
    )
    lines.append("")

    lines.append("## Per-Class Metrics")
    lines.append("")
    lines.extend(
        _markdown_table(
            ["Class", "TP", "FP", "FN", "Precision", "Recall", "F1"],
            [
                [
                    metric["label"],
                    metric["true_positives"],
                    metric["false_positives"],
                    metric["false_negatives"],
                    _markdown_float(metric["precision"]),
                    _markdown_float(metric["recall"]),
                    _markdown_float(metric["f1"]),
                ]
                for metric in report["per_class"]
            ],
        )
    )
    lines.append("")

    lines.append("## Confusion Matrix")
    lines.append("")
    lines.append(
        "Rows are ground truth labels. Columns are predicted labels. "
        "`background` represents missed or spurious detections."
    )
    lines.append("")
    column_labels = confusion["column_labels"]
    matrix_rows = []
    for row_label, row_values in zip(confusion["row_labels"], confusion["matrix"]):
        matrix_rows.append([row_label, *row_values])
    lines.extend(
        _markdown_table(
            ["Ground truth \\ Predicted", *column_labels],
            matrix_rows,
        )
    )
    lines.append("")

    lines.append("## Average Precision")
    lines.append("")
    lines.extend(
        _markdown_table(
            ["Metric", "Value"],
            [
                ["mAP@0.5", _markdown_float(map_report["map_50"])],
                ["mAP@0.75", _markdown_float(map_report["map_75"])],
                [
                    "mAP@0.5:0.95",
                    _markdown_float(map_report["map_50_95"]),
                ],
            ],
        )
    )
    lines.append("")
    lines.extend(
        _markdown_table(
            ["Class", "Ground truths", "AP@0.5", "AP@0.75", "AP@0.5:0.95"],
            [
                [
                    item["label"],
                    item["ground_truths"],
                    _markdown_float(item["ap_50"]),
                    _markdown_float(item["ap_75"]),
                    _markdown_float(item["ap_50_95"]),
                ]
                for item in map_report["per_class"]
            ],
        )
    )
    lines.append("")

    lines.append("## Size Buckets")
    lines.append("")
    lines.extend(
        _markdown_table(
            [
                "Bucket",
                "Ground truths",
                "True positives",
                "False negatives",
                "False positives",
                "Recall",
            ],
            [
                [
                    name,
                    bucket["ground_truths"],
                    bucket["true_positives"],
                    bucket["false_negatives"],
                    bucket["false_positives"],
                    _markdown_float(bucket["recall"]),
                ]
                for name, bucket in size_buckets.items()
            ],
        )
    )
    lines.append("")
    return "\n".join(lines)


def _write_temp_text(directory: Path, text: str) -> Path:
    temp_file = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=directory,
        prefix=".detection-evaluation-",
        suffix=".tmp",
        delete=False,
    )
    temp_path = Path(temp_file.name)
    try:
        with temp_file:
            temp_file.write(text)
            temp_file.flush()
    except OSError:
        temp_path.unlink(missing_ok=True)
        raise
    return temp_path


def write_reports(
    output_dir: str | Path,
    report: Mapping[str, Any],
    markdown: str,
) -> tuple[Path, Path]:
    """Write JSON and Markdown reports using temporary files."""
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    json_text = (
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    )
    json_path = output_root / REPORT_JSON_FILENAME
    markdown_path = output_root / REPORT_MARKDOWN_FILENAME

    json_temp: Path | None = None
    markdown_temp: Path | None = None
    try:
        json_temp = _write_temp_text(output_root, json_text)
        markdown_temp = _write_temp_text(output_root, markdown)
        os.replace(json_temp, json_path)
        json_temp = None
        os.replace(markdown_temp, markdown_path)
        markdown_temp = None
    finally:
        if json_temp is not None:
            json_temp.unlink(missing_ok=True)
        if markdown_temp is not None:
            markdown_temp.unlink(missing_ok=True)

    return json_path, markdown_path
