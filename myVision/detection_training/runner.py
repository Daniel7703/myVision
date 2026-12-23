"""Entry point of the training subprocess.

The manager starts this module inside the controlled workspace of a job. It
reads the job specification, runs the deployment provided backend and reports
progress, metrics and the exported artifact as JSON lines on standard output.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Mapping
from typing import Any

from myVision.detection_training.backend import load_backend

logger = logging.getLogger(__name__)

ARTIFACT_EVENT = "artifact"
ERROR_EVENT = "error"


def _emit(event: Mapping[str, Any]) -> None:
    print(json.dumps(dict(event), sort_keys=True), flush=True)


def main(argv: list[str] | None = None) -> int:
    """Run one training job.

    Args:
        argv: Command line arguments, defaulting to the process arguments

    Returns:
        The process exit code.
    """
    parser = argparse.ArgumentParser(description="Run a detection fine-tune job")
    parser.add_argument("--spec", required=True, help="Path of the job specification")
    arguments = parser.parse_args(argv)

    try:
        with open(arguments.spec, encoding="utf-8") as handle:
            spec = json.load(handle)
    except (OSError, ValueError) as err:
        print(f"Unable to read the job specification: {err}", file=sys.stderr)
        return 2

    if not isinstance(spec, dict):
        print("The job specification must be an object.", file=sys.stderr)
        return 2

    artifact_dir = spec.get("artifact_dir")

    if not isinstance(artifact_dir, str) or not artifact_dir:
        print("The job specification has no artifact directory.", file=sys.stderr)
        return 2

    try:
        backend = load_backend()
        backend.train(spec, _emit)
        files = backend.export(spec, artifact_dir)
    except Exception as err:  # noqa: BLE001 - the runner reports any backend failure
        logger.exception("The training run failed")
        _emit({"type": ERROR_EVENT, "message": str(err)})
        print(f"The training run failed: {err}", file=sys.stderr)
        return 1

    _emit({"type": ARTIFACT_EVENT, "files": [str(name) for name in files]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
