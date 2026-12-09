#!/usr/bin/env python3
"""Entry point for Claude: runs the Shomer MCP server over stdio."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shomer.mcp import main  # noqa: E402

main()
