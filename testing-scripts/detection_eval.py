"""Command line entry point for offline detection evaluation."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from myVision.detection_evaluation.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
