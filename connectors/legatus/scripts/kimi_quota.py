#!/usr/bin/env python3
"""Zero-token quota helper entrypoint for Kimi Pool #3 (reads KIMI_CODE_HOME)."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from legatuslib.kimi_quota import main  # noqa: E402


if __name__ == "__main__":
    sys.exit(main())
