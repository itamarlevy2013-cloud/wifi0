#!/usr/bin/env python3
"""Start the scanner and dashboard:  python3 run.py  (add --demo to try it without scanning)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shomer.__main__ import main  # noqa: E402

main()
