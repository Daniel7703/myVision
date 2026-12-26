---
id: detection-evaluation
title: Offline Detection Evaluation
---

## Overview

`testing-scripts/detection_eval.py` is the command line entry point for the offline detection evaluation toolkit. It reads YOLO or COCO ground truth annotations and a standardized prediction JSON file, validates every record, and writes deterministic JSON and Markdown reports. Optional OpenCV overlay images help inspect true positives, false positives, false negatives, and class confusions.

The tool is intended for comparing models, confidence thresholds, and preprocessing changes on the same recorded dataset. It does not run model inference or modify runtime configuration, databases, or WebSockets. An optional admin Web UI and API expose the same evaluation runner.

The implementation lives in `myVision/detection_evaluation/` and uses only the Python standard library, numpy, and OpenCV. It does not require supervision, matplotlib, or Pillow.

## Ground Truth Formats

### YOLO

Provide an image directory, a label directory, and a class names file with one class name per line.

```text
images/
  cam-a/
    frame-0001.jpg
labels/
  cam-a/
    frame-0001.txt
classes.txt
```

- Class IDs in label files are zero-based indexes into the class names file.
- Label lines use `class_id center_x center_y width height` with coordinates normalized to `[0, 1]`.
- Normalized boxes are converted to pixel xyxy coordinates using the actual image width and height.
- Images without a label file are treated as background images with zero ground truth boxes.
- Label files without a matching image are validation errors.
- Supported image extensions are `.jpg`, `.jpeg`, `.png`, `.bmp`, `.webp`, `.tif`, and `.tiff`.
- Images that share the same label stem, such as `frame.jpg` and `frame.png`, are rejected as duplicate label mappings.
- Out-of-range coordinates, unknown class IDs, non-finite numbers, and malformed lines are reported with the label file path and line number.

### COCO

Provide a COCO JSON file with `images`, `annotations`, and `categories`, plus the image root directory.

- Image paths are resolved relative to the image directory and must point to existing files.
- Paths must be relative and must not contain `..`.
- Duplicate image IDs, duplicate image paths, unknown `category_id` values, annotations referencing missing image IDs, invalid boxes, and out-of-bounds boxes are rejected.
- Annotation boxes must be `[x, y, width, height]` in pixels with positive width and height.
- Category names and box coordinates are mapped into the same internal representation used for YOLO datasets.
- Internal class ordering is always sorted by class name, independent of file traversal or JSON array order.

## Predictions JSON

Predictions use a list of image entries. Each entry maps a dataset relative image path to a list of predictions. Each prediction contains a class `label`, a finite `score` in `[0, 1]`, and a pixel xyxy `box` with `x2 > x1` and `y2 > y1`.

```json
[
  {
    "image": "cam-a/frame-0001.jpg",
    "predictions": [
      {
        "label": "person",
        "score": 0.92,
        "box": [120.0, 80.0, 240.0, 300.0]
      }
    ]
  }
]
```

- Image paths are normalized relative paths matching the dataset image paths.
- Images omitted from the predictions file are evaluated with zero predictions.
- Unknown images, duplicate image entries, unknown labels, non-finite values, invalid scores, invalid boxes, and out-of-bounds boxes are validation errors.
- Errors include the prediction file path and the JSON array indexes, for example `[2].predictions[1]`.
- If any validation error exists, the CLI prints every collected error and exits with a non-zero status without writing reports.

## CLI Usage

YOLO example:

```bash
PYTHONPATH=testing-scripts .venv/bin/python testing-scripts/detection_eval.py \
  --format yolo \
  --images-dir /path/to/images \
  --labels-dir /path/to/labels \
  --classes-file /path/to/classes.txt \
  --predictions /path/to/predictions.json \
  --output-dir /path/to/output \
  --confidence-threshold 0.5 \
  --iou-threshold 0.5
```

COCO example:

```bash
PYTHONPATH=testing-scripts .venv/bin/python testing-scripts/detection_eval.py \
  --format coco \
  --coco-json /path/to/annotations.json \
  --images-dir /path/to/images \
  --predictions /path/to/predictions.json \
  --output-dir /path/to/output
```

Options:

| Option | Description |
| --- | --- |
| `--format yolo\|coco` | Ground truth dataset format. Required. |
| `--images-dir DIR` | Dataset image root directory. Required. |
| `--labels-dir DIR` | YOLO label directory. Required for YOLO. |
| `--classes-file FILE` | YOLO class names file. Required for YOLO. |
| `--coco-json FILE` | COCO annotation JSON file. Required for COCO. |
| `--predictions FILE` | Standardized predictions JSON file. Required. |
| `--output-dir DIR` | Output directory for reports and optional overlays. Required. |
| `--confidence-threshold FLOAT` | Minimum score included in evaluation, inclusive. Default `0.5`. |
| `--iou-threshold FLOAT` | IoU threshold for greedy matching. Default `0.5`. |
| `--overlays` | Generate overlay images for all dataset images. |
| `--overlay-image PATH` | Generate an overlay only for one relative image path. Repeatable. |

Exit code `0` means reports were written successfully. Validation failures, unusable output directories, and report or overlay write failures return a non-zero exit code and write no partial report.

## Web UI

Administrators can open the evaluation runner from **Settings -> Detection evaluation**. The page uploads the dataset and predictions, calls the admin-only `POST /detection-evaluation/run` endpoint, and displays the report, per-class metrics, size buckets, confusion matrix, downloadable `report.json` and `report.md` reports, and optional overlay previews. It does not modify Frigate configuration or databases.

The upload form accepts standard multipart files:

- YOLO: an images ZIP archive, a labels ZIP archive with matching relative `.txt` paths, a `classes.txt` file, and a predictions JSON file.
- COCO: an images ZIP archive, an annotations JSON file with `file_name` paths relative to the images archive, and a predictions JSON file.

Archive files may be placed at the ZIP root or inside a single top-level directory such as `images/` or `labels/`. The server extracts uploads into a temporary directory and enforces a 256 MiB limit per ZIP archive, 16 MiB per JSON file, 2 MiB for `classes.txt`, 1 GiB for extracted files, and at most 10000 archive entries. Unsafe archive entries such as absolute paths, `..` traversal, symlinks, and encrypted files are rejected. Invalid datasets or predictions return structured validation issues that the page lists above the form. Overlay generation is optional and renders comparisons for every evaluated image in the response.

## Metric Semantics

### Confidence filtering and greedy matching

Predictions with `score >= confidence_threshold` are evaluated. Predictions below the threshold are counted in `predictions_below_threshold` and are excluded from matching, mAP, and size bucket false positives.

Matching is greedy per image in `(-score, box, original_index)` order. For each prediction, the matcher first looks for the highest IoU unmatched ground truth with the same label at or above the IoU threshold. If none exists, it looks for the highest IoU unmatched ground truth with a different label at or above the IoU threshold. Each ground truth can be matched at most once.

- Same-class matches are true positives.
- Cross-class matches are class confusions. They count as a false positive for the predicted class and a false negative for the ground truth class, and they are not true positives.
- Unmatched predictions are false positives and unmatched ground truths are false negatives.

### Precision, recall, F1, and averages

Per-class metrics are reported for every declared class in sorted order. Zero denominators produce `0.0` instead of `NaN` or `Infinity`.

- Micro metrics aggregate true positives, false positives, and false negatives across all classes.
- Macro metrics average per-class precision, recall, and F1 over active declared classes. A class is active when it has at least one true positive, false positive, or false negative in the configured threshold evaluation.
- Classes with no ground truth and no predictions have zero metrics.

### Confusion matrix

Confusion matrix rows are ground truth labels and columns are predicted labels. Both axes include a `background` label after the sorted declared classes.

- Same-class matches are recorded on the diagonal.
- Cross-class matches are recorded at the intersection of the ground truth class row and predicted class column.
- Unmatched ground truths are recorded in the ground truth class row and `background` column.
- Unmatched predictions are recorded in the `background` row and predicted class column.

### COCO-style mAP

Average precision uses same-class matching only and does not use cross-class confusion matches. It runs on the confidence-filtered predictions across IoU thresholds `0.5`, `0.55`, ..., `0.95`.

- Each image and class keeps the top 100 predictions by score before matching.
- Precision-recall curves use 101-point recall interpolation from `0.00` to `1.00`.
- AP@0.5, AP@0.75, and AP@0.5:0.95 are reported per class.
- Per-class AP is `0.0` when the class has no ground truth.
- mAP averages only over declared classes that have at least one ground truth. With no ground truth boxes at all, mAP values are `0.0`.

This is the project internal evaluation definition. Small differences from pycocotools can occur for edge cases such as tie ordering and box boundary conventions.

### Size buckets

Ground truth boxes and prediction false positives are grouped by continuous pixel area:

- `small`: area < 32 x 32 (1024 pixels)
- `medium`: `1024 <= area < 96 x 96` (9216 pixels)
- `large`: area >= 96 x 96 (9216 pixels)

Bucket recall uses same-class matches over ground truth boxes in that bucket. False positives, including cross-class confusion predictions, are assigned to the bucket of the prediction box area.

## Outputs

The CLI writes into `--output-dir`:

- `report.json`: machine-readable report with schema version, parameters, sorted classes, counts, micro and macro metrics, per-class metrics, confusion matrix row and column labels, mAP values, size bucket statistics, and match counts. Floats are rounded to six decimals and non-finite values are rejected before serialization.
- `report.md`: Markdown summary with parameters, failure statistics, overall metrics, per-class metrics, confusion matrix, average precision, and size buckets.

When overlay output is enabled, images are written under `<output-dir>/overlays/` while preserving each source image's relative directory structure. Source images and annotations are never modified. Overlay colors distinguish match status:

- True positive: green
- False positive: red
- False negative: yellow
- Class confusion: magenta

Each overlay draws ground truth boxes, prediction boxes, and status labels with class names and scores where available.

## Tests

Run the toolkit tests from the repository root:

```bash
PYTHONPATH=testing-scripts .venv/bin/python -m unittest discover -s testing-scripts/tests -p 'test_detection_evaluation*.py'
```

## Limitations

- The tool does not perform model inference. A separate adapter is needed to convert detector output into the standardized predictions JSON format.
- Threshold sweeps and leaderboard-style comparisons are not implemented.
- Overlays are intended for visual troubleshooting and are not used in metric computation. Dense scenes can produce overlapping labels.
- There is no dataset mutation or export feature.
