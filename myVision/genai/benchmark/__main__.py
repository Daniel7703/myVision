"""Process entry point: ``python -m myVision.genai.benchmark``."""

from __future__ import annotations

import sys

from myVision.genai.benchmark.cli import main

if __name__ == "__main__":
    sys.exit(main())
