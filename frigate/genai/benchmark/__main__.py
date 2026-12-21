"""Process entry point: ``python -m frigate.genai.benchmark``."""

from __future__ import annotations

import sys

from frigate.genai.benchmark.cli import main

if __name__ == "__main__":
    sys.exit(main())
