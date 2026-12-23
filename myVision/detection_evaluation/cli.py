"""Command line interface for offline detection evaluation."""

from __future__ import annotations

import argparse
import math
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from myVision.detection_evaluation.dataset import load_coco_dataset, load_yolo_dataset
from myVision.detection_evaluation.metrics import evaluate_predictions
from myVision.detection_evaluation.models import (
    EvaluationInputError,
    ValidationIssue,
    normalize_relative_path,
)
from myVision.detection_evaluation.predictions import load_predictions
from myVision.detection_evaluation.report import (
    build_report,
    render_markdown,
    write_reports,
)
from myVision.detection_evaluation.visualization import generate_overlays


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for the evaluation CLI."""
    parser = argparse.ArgumentParser(
        prog="detection_eval.py",
        description=(
            "Evaluate standardized detection predictions against a YOLO or "
            "COCO ground truth dataset."
        ),
    )
    parser.add_argument(
        "--format",
        choices=("yolo", "coco"),
        required=True,
        help="Ground truth dataset format",
    )
    parser.add_argument(
        "--images-dir",
        type=Path,
        required=True,
        help="Directory containing dataset images",
    )
    parser.add_argument(
        "--labels-dir",
        type=Path,
        help="YOLO label directory (required for --format yolo)",
    )
    parser.add_argument(
        "--classes-file",
        type=Path,
        help="YOLO class names file (required for --format yolo)",
    )
    parser.add_argument(
        "--coco-json",
        type=Path,
        help="COCO annotation JSON file (required for --format coco)",
    )
    parser.add_argument(
        "--predictions",
        type=Path,
        required=True,
        help="Standardized predictions JSON file",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Directory for report.json, report.md, and overlays",
    )
    parser.add_argument(
        "--confidence-threshold",
        type=float,
        default=0.5,
        help="Minimum prediction score to evaluate (default: 0.5)",
    )
    parser.add_argument(
        "--iou-threshold",
        type=float,
        default=0.5,
        help="IoU threshold for greedy matching (default: 0.5)",
    )
    parser.add_argument(
        "--overlays",
        action="store_true",
        help="Render overlay images for all dataset images",
    )
    parser.add_argument(
        "--overlay-image",
        action="append",
        default=[],
        metavar="PATH",
        help=("Render overlay only for a specific relative image path (repeatable)"),
    )
    return parser


def _print_issues(issues: Sequence[ValidationIssue]) -> None:
    print(
        f"Error: found {len(issues)} input validation issue(s):",
        file=sys.stderr,
    )
    for issue in issues:
        print(f"  {issue}", file=sys.stderr)


def _validate_thresholds(
    confidence_threshold: float, iou_threshold: float
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    if (
        not math.isfinite(confidence_threshold)
        or confidence_threshold < 0.0
        or confidence_threshold > 1.0
    ):
        issues.append(
            ValidationIssue(
                "command line",
                "--confidence-threshold",
                "confidence threshold must be a finite number within [0, 1]",
            )
        )
    if not math.isfinite(iou_threshold) or iou_threshold <= 0.0 or iou_threshold > 1.0:
        issues.append(
            ValidationIssue(
                "command line",
                "--iou-threshold",
                "IoU threshold must be a finite number within (0, 1]",
            )
        )
    return issues


def _resolve_overlay_paths(
    dataset_images: Sequence[str],
    use_all: bool,
    requested_paths: Sequence[str],
) -> tuple[tuple[str, ...], list[ValidationIssue]]:
    known_images = set(dataset_images)
    issues: list[ValidationIssue] = []
    selected: set[str] = set()
    for index, raw_path in enumerate(requested_paths):
        try:
            normalized = normalize_relative_path(raw_path)
        except ValueError as err:
            issues.append(
                ValidationIssue(
                    "command line",
                    f"--overlay-image[{index}]",
                    f"invalid image path '{raw_path}': {err}",
                )
            )
            continue
        if normalized not in known_images:
            issues.append(
                ValidationIssue(
                    "command line",
                    f"--overlay-image[{index}]",
                    f"unknown dataset image path '{normalized}'",
                )
            )
            continue
        selected.add(normalized)
    if use_all:
        selected.update(known_images)
    return tuple(sorted(selected)), issues


def _ensure_output_dir(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    if not output_dir.is_dir():
        raise OSError(f"output path is not a directory: '{output_dir}'")
    probe = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=output_dir,
        prefix=".detection-evaluation-probe-",
        suffix=".tmp",
        delete=True,
    )
    probe.close()


def run(argv: Sequence[str] | None = None) -> int:
    """Run the evaluation CLI and return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    config_issues: list[ValidationIssue] = []
    if args.format == "yolo":
        if args.labels_dir is None:
            config_issues.append(
                ValidationIssue(
                    "command line",
                    "--format yolo",
                    "--labels-dir is required for YOLO datasets",
                )
            )
        if args.classes_file is None:
            config_issues.append(
                ValidationIssue(
                    "command line",
                    "--format yolo",
                    "--classes-file is required for YOLO datasets",
                )
            )
    else:
        if args.coco_json is None:
            config_issues.append(
                ValidationIssue(
                    "command line",
                    "--format coco",
                    "--coco-json is required for COCO datasets",
                )
            )
    config_issues.extend(
        _validate_thresholds(args.confidence_threshold, args.iou_threshold)
    )
    if config_issues:
        _print_issues(config_issues)
        return 1

    try:
        if args.format == "yolo":
            assert args.labels_dir is not None
            assert args.classes_file is not None
            dataset = load_yolo_dataset(
                args.images_dir,
                args.labels_dir,
                args.classes_file,
            )
        else:
            assert args.coco_json is not None
            dataset = load_coco_dataset(
                args.coco_json,
                args.images_dir,
            )
    except EvaluationInputError as err:
        _print_issues(err.issues)
        return 1

    try:
        predictions = load_predictions(args.predictions, dataset)
    except EvaluationInputError as err:
        _print_issues(err.issues)
        return 1

    overlay_paths, overlay_issues = _resolve_overlay_paths(
        dataset.image_paths(),
        args.overlays,
        args.overlay_image,
    )
    if overlay_issues:
        _print_issues(overlay_issues)
        return 1

    result = evaluate_predictions(
        dataset,
        predictions,
        confidence_threshold=args.confidence_threshold,
        iou_threshold=args.iou_threshold,
    )
    report = build_report(result)
    markdown = render_markdown(report)

    try:
        _ensure_output_dir(args.output_dir)
    except OSError as err:
        print(
            f"Error: output directory is not usable: {err}",
            file=sys.stderr,
        )
        return 1

    written_overlays: list[Path] = []
    if overlay_paths:
        try:
            written_overlays = generate_overlays(
                dataset,
                result,
                args.images_dir,
                args.output_dir,
                overlay_paths,
            )
        except (OSError, ValueError) as err:
            print(
                f"Error: failed to generate overlays: {err}",
                file=sys.stderr,
            )
            return 1

    try:
        json_path, markdown_path = write_reports(args.output_dir, report, markdown)
    except (OSError, ValueError) as err:
        print(
            f"Error: failed to write reports: {err}",
            file=sys.stderr,
        )
        return 1

    print(
        f"Evaluated {len(dataset.images)} image(s), "
        f"{result.counts.ground_truths} ground truth box(es), "
        f"{result.counts.predictions_evaluated} prediction(s)."
    )
    print(f"Reports written to {json_path} and {markdown_path}")
    if written_overlays:
        print(f"Overlay images written: {len(written_overlays)}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point wrapper returning an integer exit code."""
    return run(argv)
